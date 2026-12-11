import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Generator, List, Tuple

from app.ai_engine.model_selector import resolve_active_models
from app.audio_engine.analyzer import extract_wav_and_analyze_audio
from app.audio_engine.transcriber import transcribe_audio
from app.clipper.analyzer import analyze_context_with_llm, snap_to_complete_sentences
from app.clipper.downloader import download_youtube_video, parse_chat_spikes, parse_multiple_youtube_urls
from app.core.config import DEFAULT_CORTES_DIR, LOCAL_VIDS_DIR, PREFETCH_DIR, VIDEO_EXTS
from app.core.hardware import detect_hardware
from app.core.logger import get_logger
from app.core.security import check_disk_space, sanitize_filename, validate_output_directory
from app.core.storage import (
    append_historico,
    build_smart_folder_name,
    file_signature,
    load_historico,
    save_post_kit_and_schedule,
)
from app.core.task_manager import TASK_MANAGER, trigger_pc_shutdown
from app.video_engine.ffmpeg_utils import probe_media, render_dual_clips
from app.video_engine.subtitles import generate_custom_ass
from app.video_engine.vision import detect_webcam_region, verify_clip_with_vision

logger = get_logger("clipper_pipeline")


def _collect_tasks(source_mode: str, yt_urls_text: str, skip_history: bool) -> List[Dict[str, Any]]:
    hist = set() if skip_history else load_historico()
    tasks: List[Dict[str, Any]] = []

    if source_mode in ["Vídeos Locais (Pasta Videos_Locais)", "Ambos"] and LOCAL_VIDS_DIR.exists():
        for f in sorted(LOCAL_VIDS_DIR.iterdir()):
            if f.is_file() and f.suffix.lower() in VIDEO_EXTS:
                sig = file_signature(f)
                if sig not in hist:
                    tasks.append({"type": "local", "id": sig, "path": f, "title": f.stem})

    if source_mode in ["YouTube (Canal, Playlists ou Vídeos Avulsos)", "Ambos"] and yt_urls_text and yt_urls_text.strip():
        for vid_id, vid_link, vid_title in parse_multiple_youtube_urls(yt_urls_text.strip()):
            if vid_id not in hist:
                tasks.append({"type": "yt", "id": vid_id, "url": vid_link, "title": vid_title})

    return tasks


def analyze_clips_for_review(
    source_mode: str,
    content_style: str,
    yt_urls_text: str,
    custom_keywords: str,
    max_clips_per_video: int,
    skip_history: bool,
    whisper_lang: str,
) -> Generator[Tuple[str, List[List[Any]], Dict[str, Any]], None, None]:
    """Etapa 1 opcional: analisa os videos e gera lista revisavel antes da exportacao."""
    logs: List[str] = []
    review_rows: List[List[Any]] = []
    state_payload: Dict[str, Any] = {"items": []}

    def log(msg: str) -> Tuple[str, List[List[Any]], Dict[str, Any]]:
        ts = time.strftime("%H:%M:%S")
        logs.append(f"[{ts}] {msg}")
        return "\n".join(logs[-40:]), review_rows, state_payload

    hw = detect_hardware()
    text_model, vision_model = resolve_active_models(hw)

    with TASK_MANAGER.job_context("Análise para Revisão de Cortes", "clipper") as job:
        try:
            yield log("Mapeando vídeos para análise e revisão...")
            tasks = _collect_tasks(source_mode, yt_urls_text, skip_history)
            if not tasks:
                TASK_MANAGER.finish_job(job.job_id, "completed")
                yield log("⚠️ Nenhum vídeo novo encontrado.")
                return

            for idx, task in enumerate(tasks, 1):
                if job.cancel_event.is_set():
                    raise InterruptedError("Análise cancelada pelo usuário.")

                TASK_MANAGER.update_stage(job.job_id, f"Analisando {idx}/{len(tasks)}: {task['title']}", (idx - 1) / len(tasks) * 100)
                yield log(f"=== [{idx}/{len(tasks)}] Analisando: {task['title']} ===")

                if task["type"] == "yt":
                    yield log("Baixando vídeo do YouTube...")
                    vpath, chat_path = download_youtube_video(task["url"], task["id"], PREFETCH_DIR, 0, job.cancel_event)
                else:
                    vpath, chat_path = task["path"], None

                info = probe_media(vpath)
                if not info.valid or not info.has_video:
                    yield log(f"[AVISO] Vídeo inválido ignorado: {task['title']} ({info.error})")
                    continue

                yield log("Extraindo áudio e transcrevendo com Faster-Whisper...")
                wav_path, audio_peaks = extract_wav_and_analyze_audio(vpath, job.temp_dir)
                chat_spikes = parse_chat_spikes(chat_path)
                words = transcribe_audio(wav_path, language=whisper_lang, hw=hw)

                yield log(f"Analisando contexto com IA ({text_model})...")
                candidates = analyze_context_with_llm(words, audio_peaks, chat_spikes, text_model, content_style, custom_keywords)
                if max_clips_per_video > 0:
                    candidates = candidates[: int(max_clips_per_video)]

                video_entry = {
                    "task": {**task, "path": str(vpath)},
                    "words": words,
                    "duration": info.duration,
                    "clips": [],
                }

                for c_idx, cand in enumerate(candidates, 1):
                    if not verify_clip_with_vision(vpath, cand, vision_model, job.temp_dir):
                        yield log(f"   -> Candidato #{c_idx} descartado pela visão (cena estática).")
                        continue
                    s_fin, e_fin = snap_to_complete_sentences(words, float(cand["inicio"]), float(cand["fim"]), info.duration)
                    if (e_fin - s_fin) < 13.5:
                        continue
                    clip_obj = {
                        "approved": True,
                        "inicio": s_fin,
                        "fim": e_fin,
                        "categoria": cand.get("categoria", "Destaque"),
                        "nota": cand.get("nota", 7),
                        "titulo_curto": cand.get("titulo_curto", f"Corte_{c_idx}"),
                        "headline_shorts": cand.get("headline_shorts", "MOMENTO VIRAL"),
                        "descricao_post": cand.get("descricao_post", ""),
                        "hashtags": cand.get("hashtags", "#shorts #viral"),
                        "motivo": cand.get("motivo", ""),
                    }
                    video_entry["clips"].append(clip_obj)
                    review_rows.append([
                        True,
                        task["title"][:28],
                        s_fin,
                        e_fin,
                        round(e_fin - s_fin, 1),
                        clip_obj["categoria"],
                        clip_obj["nota"],
                        clip_obj["titulo_curto"],
                        clip_obj["headline_shorts"],
                        clip_obj["motivo"][:60],
                    ])
                state_payload["items"].append(video_entry)

            TASK_MANAGER.finish_job(job.job_id, "completed")
            yield log(f"✅ Análise concluída! {len(review_rows)} cortes prontos para revisão na tabela abaixo.")
        except Exception as exc:
            logger.exception("Erro na análise de revisão: %s", exc)
            yield log(f"❌ Erro na análise: {exc}")
            raise


def export_reviewed_clips(
    review_table: Any,
    state_payload: Dict[str, Any],
    content_style: str,
    output_folder: str,
    bg_style: str,
    webcam_mode: str,
    sub_style: str,
    primary_hex: str,
    highlight_hex: str,
    font_size: int,
    margin_v: int,
    wm_text: str,
    wm_mode: str,
    wm_pos: str,
    auto_shutdown: bool,
) -> Generator[Tuple[str, List[Tuple[str, str]]], None, None]:
    logs: List[str] = []
    gallery: List[Tuple[str, str]] = []

    def log(msg: str) -> Tuple[str, List[Tuple[str, str]]]:
        ts = time.strftime("%H:%M:%S")
        logs.append(f"[{ts}] {msg}")
        return "\n".join(logs[-40:]), gallery

    items = (state_payload or {}).get("items") or []
    if not items:
        yield log("⚠️ Nenhum corte analisado em memória. Clique primeiro em 'Analisar para Revisão'.")
        return

    out_root = validate_output_directory(output_folder, DEFAULT_CORTES_DIR)
    ok_disk, free_gb = check_disk_space(out_root, min_free_gb=1.5)
    if not ok_disk:
        yield log(f"❌ Espaço insuficiente em disco ({free_gb:.1f} GB).")
        return

    # Extrai linhas editadas pelo usuario no Dataframe do Gradio
    rows = review_table.values.tolist() if hasattr(review_table, "values") else list(review_table or [])
    prefix_tag = "vid" if "Editado" in content_style else "live"
    had_errors = False
    total_exported = 0

    with TASK_MANAGER.job_context("Exportação de Cortes Revisados", "clipper") as job:
        row_cursor = 0
        for v_item in items:
            if job.cancel_event.is_set():
                raise InterruptedError("Exportação cancelada pelo usuário.")
            task = v_item["task"]
            vpath = Path(task["path"])
            words = v_item["words"]
            clips = v_item["clips"]
            item_tag, smart_folder = build_smart_folder_name(prefix_tag, task["title"])
            item_out_dir = out_root / smart_folder
            item_out_dir.mkdir(parents=True, exist_ok=True)
            approved_for_video = 0

            for c_idx, clip in enumerate(clips, 1):
                if row_cursor < len(rows):
                    r = rows[row_cursor]
                    is_ok = bool(r[0])
                    s_fin = float(r[2])
                    e_fin = float(r[3])
                    titulo = str(r[7] or clip["titulo_curto"])
                    headline = str(r[8] or clip["headline_shorts"])
                else:
                    is_ok = clip["approved"]
                    s_fin, e_fin = clip["inicio"], clip["fim"]
                    titulo, headline = clip["titulo_curto"], clip["headline_shorts"]
                row_cursor += 1

                if not is_ok or (e_fin - s_fin) < 5.0:
                    continue

                try:
                    corte_nome = sanitize_filename(titulo, max_len=45)
                    ass_file = job.temp_dir / f"rev_{total_exported}_{c_idx}.ass"
                    generate_custom_ass(
                        words, s_fin, e_fin, headline, ass_file,
                        sub_style, primary_hex, highlight_hex, font_size, margin_v,
                        wm_text, wm_mode, wm_pos,
                    )
                    out_comleg = item_out_dir / f"{item_tag}_{corte_nome}_[comleg].mp4"
                    out_semleg = item_out_dir / f"{item_tag}_{corte_nome}_[semleg].mp4"

                    cam_crop = None
                    if webcam_mode == "Automático (Detecta Webcam e coloca no topo)":
                        _, cam_crop = detect_webcam_region(vpath, s_fin, e_fin)

                    yield log(f"Renderizando corte aprovado: {corte_nome} ({s_fin:.1f}s -> {e_fin:.1f}s)...")
                    render_dual_clips(vpath, s_fin, e_fin, bg_style, cam_crop, ass_file, out_comleg, out_semleg)
                    save_post_kit_and_schedule(
                        item_out_dir, out_comleg, headline,
                        clip.get("descricao_post", headline), clip.get("hashtags", "#shorts #viral"),
                        total_exported,
                    )
                    gallery.append((str(out_comleg), f"{smart_folder} | {corte_nome}"))
                    approved_for_video += 1
                    total_exported += 1
                except Exception as exc:
                    had_errors = True
                    logger.error("Erro ao renderizar corte revisado %s: %s", titulo, exc)
                    yield log(f"❌ Erro ao renderizar '{titulo}': {exc}")

            if approved_for_video > 0:
                append_historico(task["id"], task["title"], "clipper_revisado", str(item_out_dir), approved_for_video)
            if task["type"] == "yt" and vpath.exists():
                vpath.unlink(missing_ok=True)

        TASK_MANAGER.finish_job(job.job_id, "failed" if had_errors else "completed")
        yield log(f"🎉 Exportação finalizada: {total_exported} corte(s) gerados.")

        if auto_shutdown:
            can_sd, reason = TASK_MANAGER.can_auto_shutdown(job, had_errors=had_errors or total_exported == 0)
            if can_sd:
                ok_sd, msg_sd = trigger_pc_shutdown(60)
                yield log(f"⚠️ {msg_sd}")
            else:
                yield log(f"ℹ️ {reason}")


def run_clips_pipeline(
    source_mode: str,
    content_style: str,
    yt_urls_text: str,
    custom_keywords: str,
    output_folder: str,
    countdown_mins: int,
    parallel_pipeline: bool,
    bg_style: str,
    webcam_mode: str,
    max_clips_per_video: int,
    skip_history: bool,
    whisper_lang: str,
    sub_style: str,
    primary_hex: str,
    highlight_hex: str,
    font_size: int,
    margin_v: int,
    wm_text: str,
    wm_mode: str,
    wm_pos: str,
    auto_shutdown: bool,
) -> Generator[Tuple[str, List[Tuple[str, str]]], None, None]:
    logs: List[str] = []
    gallery: List[Tuple[str, str]] = []

    def log(msg: str) -> Tuple[str, List[Tuple[str, str]]]:
        ts = time.strftime("%H:%M:%S")
        logs.append(f"[{ts}] {msg}")
        return "\n".join(logs[-40:]), gallery

    out_root = validate_output_directory(output_folder, DEFAULT_CORTES_DIR)
    ok_disk, free_gb = check_disk_space(out_root, min_free_gb=2.0)
    if not ok_disk:
        yield log(f"❌ Espaço em disco insuficiente ({free_gb:.1f} GB). Libere pelo menos 2 GB.")
        return

    hw = detect_hardware()
    text_model, vision_model = resolve_active_models(hw)

    shutil.rmtree(PREFETCH_DIR, ignore_errors=True)
    PREFETCH_DIR.mkdir(parents=True, exist_ok=True)

    with TASK_MANAGER.job_context("Linha de Produção de Cortes", "clipper") as job:
        yield log(f"🚀 Iniciando Mark 3.0 | Linha Paralela: {'ATIVADA ⚡' if parallel_pipeline else 'Desativada'} | Modelo: {text_model}")
        tasks = _collect_tasks(source_mode, yt_urls_text, skip_history)
        if not tasks:
            TASK_MANAGER.finish_job(job.job_id, "completed")
            yield log("⚠️ Nenhum vídeo novo encontrado! Verifique os links ou a pasta Videos_Locais.")
            return

        executor = ThreadPoolExecutor(max_workers=1)
        prefetch_futures: Dict[str, Any] = {}

        def schedule_next_yt(current_idx: int) -> None:
            if not parallel_pipeline:
                return
            for nxt_i in range(current_idx + 1, len(tasks)):
                nxt_task = tasks[nxt_i]
                if nxt_task["type"] == "yt" and nxt_task["id"] not in prefetch_futures:
                    wait_s = int(countdown_mins * 60)
                    prefetch_futures[nxt_task["id"]] = executor.submit(
                        download_youtube_video, nxt_task["url"], nxt_task["id"], PREFETCH_DIR, wait_s, job.cancel_event
                    )
                    break

        yt_processed = 0
        total_clips_created = 0
        had_errors = False
        prefix_tag = "vid" if "Editado" in content_style else "live"

        try:
            for idx, task in enumerate(tasks):
                if job.cancel_event.is_set():
                    raise InterruptedError("Produção cancelada pelo usuário.")

                TASK_MANAGER.update_stage(job.job_id, f"Vídeo {idx+1}/{len(tasks)}: {task['title']}", (idx / len(tasks)) * 100)
                item_tag, smart_folder = build_smart_folder_name(prefix_tag, task["title"])
                item_out_dir = out_root / smart_folder
                item_out_dir.mkdir(parents=True, exist_ok=True)

                yield log(f"=== [{idx+1}/{len(tasks)}] {smart_folder} ===")
                video_path: Path | None = None
                chat_path: Path | None = None

                try:
                    if task["type"] == "yt":
                        if task["id"] in prefetch_futures:
                            yield log("⚡ Linha Paralela: Recebendo próximo vídeo pré-baixado...")
                            video_path, chat_path = prefetch_futures[task["id"]].result()
                        else:
                            if yt_processed > 0 and countdown_mins > 0:
                                wait_s = int(countdown_mins * 60)
                                while wait_s > 0:
                                    if job.cancel_event.is_set():
                                        raise InterruptedError("Cancelado durante pausa entre downloads.")
                                    m, s = divmod(wait_s, 60)
                                    yield log(f"⏳ Aguardando {m:02d}:{s:02d} antes de baixar...")
                                    time.sleep(1)
                                    wait_s -= 1
                            yield log("Baixando vídeo do YouTube...")
                            video_path, chat_path = download_youtube_video(task["url"], task["id"], PREFETCH_DIR, 0, job.cancel_event)
                        yt_processed += 1
                    else:
                        video_path, chat_path = task["path"], None

                    if parallel_pipeline:
                        schedule_next_yt(idx)
                        if any(t["type"] == "yt" for t in tasks[idx + 1 :]):
                            yield log("⚡ Linha Paralela: Próximo vídeo agendado em segundo plano!")

                    info = probe_media(video_path)
                    if not info.valid or not info.has_video:
                        raise RuntimeError(f"Vídeo inválido/corrompido: {info.error}")

                    yield log("Analisando áudio e transcrevendo falas...")
                    wav_path, audio_peaks = extract_wav_and_analyze_audio(video_path, job.temp_dir)
                    chat_spikes = parse_chat_spikes(chat_path)
                    words = transcribe_audio(wav_path, language=whisper_lang, hw=hw)

                    yield log("Selecionando melhores momentos com IA...")
                    candidates = analyze_context_with_llm(words, audio_peaks, chat_spikes, text_model, content_style, custom_keywords)
                    if max_clips_per_video > 0:
                        candidates = candidates[: int(max_clips_per_video)]

                    approved = 0
                    for c_idx, cand in enumerate(candidates, 1):
                        if job.cancel_event.is_set():
                            raise InterruptedError("Cancelado pelo usuário.")

                        yield log(f"Verificando corte {c_idx}/{len(candidates)} ({cand.get('categoria', 'Destaque')})...")
                        if not verify_clip_with_vision(video_path, cand, vision_model, job.temp_dir):
                            yield log("   -> Descartado pela visão (cena estática).")
                            continue

                        s_final, e_final = snap_to_complete_sentences(words, float(cand["inicio"]), float(cand["fim"]), info.duration)
                        if (e_final - s_final) < 14.0:
                            continue

                        corte_nome = sanitize_filename(cand.get("titulo_curto", f"Corte_{c_idx}"), max_len=45)
                        headline = cand.get("headline_shorts", corte_nome.replace("_", " ").upper())
                        ass_file = job.temp_dir / f"sub_{idx}_{c_idx}.ass"

                        generate_custom_ass(
                            words, s_final, e_final, headline, ass_file,
                            sub_style, primary_hex, highlight_hex, font_size, margin_v,
                            wm_text, wm_mode, wm_pos,
                        )
                        out_comleg = item_out_dir / f"{item_tag}_{corte_nome}_[comleg].mp4"
                        out_semleg = item_out_dir / f"{item_tag}_{corte_nome}_[semleg].mp4"

                        cam_crop = None
                        if webcam_mode == "Automático (Detecta Webcam e coloca no topo)":
                            has_cam, cam_crop = detect_webcam_region(video_path, s_final, e_final)
                            if has_cam:
                                yield log("   -> Webcam detectada! Aplicando Split-Screen.")

                        yield log(f"Renderizando {corte_nome}...")
                        render_dual_clips(video_path, s_final, e_final, bg_style, cam_crop, ass_file, out_comleg, out_semleg)
                        save_post_kit_and_schedule(
                            item_out_dir, out_comleg, headline,
                            cand.get("descricao_post", headline), cand.get("hashtags", "#shorts #viral"),
                            total_clips_created,
                        )
                        gallery.append((str(out_comleg), f"{smart_folder} | {corte_nome}"))
                        approved += 1
                        total_clips_created += 1

                    append_historico(task["id"], task["title"], "clipper", str(item_out_dir), approved)
                    yield log(f"✅ Concluído! {approved} cortes salvos em: {item_out_dir}")
                except InterruptedError:
                    raise
                except Exception as exc:
                    had_errors = True
                    logger.exception("Erro ao processar %s: %s", task["title"], exc)
                    yield log(f"❌ [ERRO] {task['title']}: {exc}")
                finally:
                    if task["type"] == "yt" and video_path and video_path.exists():
                        video_path.unlink(missing_ok=True)
                    if chat_path and chat_path.exists():
                        chat_path.unlink(missing_ok=True)

            TASK_MANAGER.finish_job(job.job_id, "failed" if had_errors else "completed")
            yield log(f"🎉 LINHA DE PRODUÇÃO FINALIZADA! Total de cortes: {total_clips_created}")

            if auto_shutdown:
                can_sd, reason = TASK_MANAGER.can_auto_shutdown(job, had_errors=had_errors or total_clips_created == 0)
                if can_sd:
                    _, msg_sd = trigger_pc_shutdown(60)
                    yield log(f"⚠️ {msg_sd}")
                else:
                    yield log(f"ℹ️ {reason}")
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
