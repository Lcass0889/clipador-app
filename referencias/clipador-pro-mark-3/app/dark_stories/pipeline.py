import time
from pathlib import Path
from typing import Generator, List, Tuple

from app.ai_engine.model_selector import resolve_active_models
from app.audio_engine.tts_engine import estimate_wpm, synthesize_narration
from app.core.config import DEFAULT_CORTES_DIR, load_settings
from app.core.hardware import detect_hardware
from app.core.logger import get_logger
from app.core.security import check_disk_space, sanitize_filename, validate_output_directory
from app.core.storage import append_historico, build_smart_folder_name, save_post_kit_and_schedule
from app.core.task_manager import TASK_MANAGER, trigger_pc_shutdown
from app.dark_stories.cliffhanger import select_intelligent_cliffhanger_cuts
from app.dark_stories.generator import (
    MAX_EXTRA_CHAPTERS,
    MAX_TOTAL_CHAPTERS,
    generate_chapter_text,
    generate_extension_focus,
    generate_story_outline,
    plan_story_targets,
)
from app.dark_stories.memory import update_memory_after_chapter
from app.video_engine.ffmpeg_utils import (
    build_long_background_video,
    concat_audio_files,
    mux_video_audio_ass,
)
from app.video_engine.subtitles import generate_custom_ass

logger = get_logger("dark_pipeline")


def run_dark_story_pipeline(
    niche_choice: str,
    custom_topic: str,
    voice_choice: str,
    target_minutes: int,
    cliffhanger_cuts_count: int,
    output_folder: str,
    tts_speed: float,
    allow_online_fallback: bool,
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
    ok_disk, free_gb = check_disk_space(out_root, min_free_gb=3.0)
    if not ok_disk:
        yield log(f"❌ Espaço em disco insuficiente ({free_gb:.1f} GB). Libere pelo menos 3 GB.")
        return

    hw = detect_hardware()
    text_model, _ = resolve_active_models(hw)
    target_mins = max(3, int(target_minutes))
    target_secs = target_mins * 60.0
    est_wpm = estimate_wpm(voice_choice, tts_speed)
    target_total_words, num_chapters, words_per_chapter = plan_story_targets(target_mins, est_wpm)

    with TASK_MANAGER.job_context(f"Fábrica Dark ({target_mins}m)", "dark_stories") as job:
        try:
            yield log(
                f"🚀 Iniciando Fábrica Dark Mark 3.0 | Meta: {target_mins} min (~{target_total_words} palavras em {num_chapters} capítulos) | "
                f"Modelo: {text_model} | Voz: {voice_choice.split('—')[0].strip()}"
            )
            TASK_MANAGER.update_stage(job.job_id, "Planejando Bíblia da História", 5)
            plan, memory = generate_story_outline(text_model, niche_choice, custom_topic, num_chapters)
            title = plan["titulo_epico"]
            caps = plan["capitulos"]

            tag, smart_folder = build_smart_folder_name("dark", title)
            item_out_dir = out_root / smart_folder
            item_out_dir.mkdir(parents=True, exist_ok=True)
            script_path = item_out_dir / f"{tag}_ROTEIRO_COMPLETO.txt"
            script_path.write_text(
                f"TÍTULO: {title}\nGÊNERO: {niche_choice}\n"
                f"AVISO: História fictícia original inspirada no formato de relatos.\n"
                f"SINOPSE: {memory.sinopse_mestra}\n{'='*60}\n",
                encoding="utf-8",
            )

            all_words = []
            chapter_mp3s: List[Path] = []
            current_offset = 0.0
            total_words_written = 0
            engine_used = ""

            # Escreve e narra os capitulos intermediarios (1 .. N-1)
            intermediate_caps = caps[:-1]
            final_cap = caps[-1]
            chapter_idx = 0

            for cap in intermediate_caps:
                if job.cancel_event.is_set():
                    raise InterruptedError("Produção Dark cancelada pelo usuário.")
                chapter_idx += 1
                pct = 10 + (chapter_idx / (num_chapters + 2)) * 55
                TASK_MANAGER.update_stage(job.job_id, f"Capítulo {chapter_idx}/{num_chapters}", pct)
                yield log(f"✍️ Escrevendo e narrando Cap.{chapter_idx}: {str(cap.get('foco', ''))[:52]}...")

                ch_text = generate_chapter_text(
                    text_model, memory, chapter_idx, num_chapters,
                    str(cap.get("foco", "")), words_per_chapter, is_final=False
                )
                total_words_written += len(ch_text.split())
                with open(script_path, "a", encoding="utf-8") as rf:
                    rf.write(f"\n--- CAPÍTULO {chapter_idx} ---\n{ch_text}\n")

                ch_mp3 = job.temp_dir / f"ch_{chapter_idx:02d}.mp3"
                ch_words, ch_dur, engine_used = synthesize_narration(
                    ch_text, voice_choice, ch_mp3, job.temp_dir, speed=tts_speed, allow_online_fallback=allow_online_fallback
                )
                if ch_dur <= 0.5:
                    raise RuntimeError(f"Áudio do Capítulo {chapter_idx} ficou vazio ou inválido.")

                for w in ch_words:
                    all_words.append({
                        "word": w["word"],
                        "start": float(w["start"]) + current_offset,
                        "end": float(w["end"]) + current_offset,
                    })
                chapter_mp3s.append(ch_mp3)
                current_offset += ch_dur
                update_memory_after_chapter(text_model, memory, chapter_idx, ch_text)
                yield log(f"   -> Cap.{chapter_idx} concluído ({ch_dur:.1f}s | Acumulado: {current_offset/60.0:.1f} min)")

            # Verificacao adaptativa de duracao ANTES do capitulo final
            extra_count = 0
            expected_final_secs = (words_per_chapter / max(90.0, est_wpm)) * 60.0
            while (
                (current_offset + expected_final_secs) < (target_secs * 0.85)
                and extra_count < MAX_EXTRA_CHAPTERS
                and (chapter_idx + 1) < MAX_TOTAL_CHAPTERS
            ):
                if job.cancel_event.is_set():
                    raise InterruptedError("Produção Dark cancelada pelo usuário.")
                extra_count += 1
                chapter_idx += 1
                extra_focus = generate_extension_focus(text_model, memory, chapter_idx)
                yield log(
                    f"⏱️ Duração projetada ({(current_offset + expected_final_secs)/60.0:.1f} min) abaixo da meta ({target_mins} min). "
                    f"Gerando Cap. extra {chapter_idx}: {extra_focus[:48]}..."
                )
                ch_text = generate_chapter_text(
                    text_model, memory, chapter_idx, chapter_idx + 1,
                    extra_focus, words_per_chapter, is_final=False
                )
                total_words_written += len(ch_text.split())
                with open(script_path, "a", encoding="utf-8") as rf:
                    rf.write(f"\n--- CAPÍTULO {chapter_idx} (EXPANSÃO) ---\n{ch_text}\n")

                ch_mp3 = job.temp_dir / f"ch_{chapter_idx:02d}.mp3"
                ch_words, ch_dur, engine_used = synthesize_narration(
                    ch_text, voice_choice, ch_mp3, job.temp_dir, speed=tts_speed, allow_online_fallback=allow_online_fallback
                )
                for w in ch_words:
                    all_words.append({
                        "word": w["word"],
                        "start": float(w["start"]) + current_offset,
                        "end": float(w["end"]) + current_offset,
                    })
                chapter_mp3s.append(ch_mp3)
                current_offset += ch_dur
                update_memory_after_chapter(text_model, memory, chapter_idx, ch_text)

            # Capitulo final (Climax & Conclusao)
            chapter_idx += 1
            yield log(f"✍️ Escrevendo e narrando Capítulo Final ({chapter_idx})...")
            final_text = generate_chapter_text(
                text_model, memory, chapter_idx, chapter_idx,
                str(final_cap.get("foco", "Clímax final e conclusão completa.")),
                words_per_chapter, is_final=True
            )
            total_words_written += len(final_text.split())
            with open(script_path, "a", encoding="utf-8") as rf:
                rf.write(f"\n--- CAPÍTULO FINAL ({chapter_idx}) ---\n{final_text}\n")

            final_mp3 = job.temp_dir / f"ch_{chapter_idx:02d}.mp3"
            f_words, f_dur, engine_used = synthesize_narration(
                final_text, voice_choice, final_mp3, job.temp_dir, speed=tts_speed, allow_online_fallback=allow_online_fallback
            )
            for w in f_words:
                all_words.append({
                    "word": w["word"],
                    "start": float(w["start"]) + current_offset,
                    "end": float(w["end"]) + current_offset,
                })
            chapter_mp3s.append(final_mp3)
            current_offset += f_dur

            # Concatena audio mestre e verifica duracao final real
            TASK_MANAGER.update_stage(job.job_id, "Unindo áudio mestre", 68)
            master_audio = job.temp_dir / "master_story.mp3"
            total_story_dur = concat_audio_files(chapter_mp3s, master_audio, job.temp_dir)
            mins_real, secs_real = divmod(int(round(total_story_dur)), 60)
            yield log(
                f"🎙️ Narração concluída via {engine_used}! Duração real: {mins_real:02d}:{secs_real:02d} "
                f"({total_words_written} palavras | Meta: {target_mins} min)."
            )

            # Fundo 16:9 normalizado + Renderizacao video completo
            TASK_MANAGER.update_stage(job.job_id, "Montando vídeo 16:9", 76)
            yield log("🎬 Montando vídeo de fundo contínuo (16:9)...")
            bg_long_h = job.temp_dir / "bg_long_16x9.mp4"
            build_long_background_video(total_story_dur, bg_long_h, job.temp_dir, is_vertical=False)

            ass_long = job.temp_dir / "long_story.ass"
            generate_custom_ass(
                all_words, 0.0, total_story_dur, title, ass_long,
                sub_style, primary_hex, highlight_hex, font_size, 110,
                wm_text, wm_mode, wm_pos, play_res_x=1920, play_res_y=1080,
            )

            out_full_video = item_out_dir / f"{tag}_{sanitize_filename(title)}_[VIDEO_COMPLETO_16x9].mp4"
            yield log("🎞️ Renderizando VÍDEO COMPLETO (16:9) H.264/AAC com legendas...")
            mux_video_audio_ass(bg_long_h, master_audio, ass_long, out_full_video, crf=20, preset="veryfast")
            save_post_kit_and_schedule(
                item_out_dir, out_full_video,
                f"{title} (HISTÓRIA COMPLETA)", plan.get("descricao_youtube", title),
                plan.get("hashtags", "#historias #ficcao #suspense"), 0,
                platforms="YouTube (16:9)",
            )

            # Cortes verticais 9:16 inteligentes
            n_cuts = int(cliffhanger_cuts_count)
            if n_cuts > 0 and total_story_dur > 45.0:
                TASK_MANAGER.update_stage(job.job_id, "Selecionando cortes de cliffhanger", 86)
                yield log(f"🔥 Analisando transcrição para extrair {n_cuts} Cortes de Cliffhanger inteligentes (9:16)...")
                cliff_cuts = select_intelligent_cliffhanger_cuts(all_words, total_story_dur, n_cuts, text_model, title)

                if cliff_cuts:
                    bg_vert = job.temp_dir / "bg_vert_9x16.mp4"
                    build_long_background_video(65.0, bg_vert, job.temp_dir, is_vertical=True)

                    for c_i, cut in enumerate(cliff_cuts, 1):
                        if job.cancel_event.is_set():
                            raise InterruptedError("Cancelado durante renderização dos cortes 9:16.")
                        s_snap, e_snap = float(cut["inicio"]), float(cut["fim"])
                        dur_cut = e_snap - s_snap
                        cut_ass = job.temp_dir / f"cliff_{c_i}.ass"
                        generate_custom_ass(
                            all_words, s_snap, e_snap, cut["gancho"], cut_ass,
                            sub_style, primary_hex, highlight_hex, font_size, margin_v,
                            wm_text, wm_mode, wm_pos, play_res_x=1080, play_res_y=1920,
                            footer_cta="👇 HISTÓRIA COMPLETA NO CANAL 👇",
                        )
                        out_cliff = item_out_dir / f"{tag}_CORTE_CLIFF_{c_i:02d}_[9x16].mp4"
                        yield log(f"   -> Renderizando Corte #{c_i} ({cut['categoria']} | {dur_cut:.1f}s)...")
                        mux_video_audio_ass(
                            bg_vert, master_audio, cut_ass, out_cliff,
                            bg_seek=0.0, audio_seek=s_snap, duration=dur_cut, crf=18, preset="medium",
                        )
                        save_post_kit_and_schedule(
                            item_out_dir, out_cliff,
                            f"{title} (Parte {c_i}) - {cut['gancho']}",
                            f"{cut.get('motivo', '')} Assista à história completa no canal! {plan.get('hashtags', '')}",
                            plan.get("hashtags", "#shorts #suspense #historias"), c_i,
                        )
                        gallery.append((str(out_cliff), f"Cliffhanger #{c_i} ({cut['categoria']}) | {title}"))

            append_historico(f"dark_{tag}", title, "dark_stories", str(item_out_dir), 1 + len(gallery))
            TASK_MANAGER.finish_job(job.job_id, "completed")
            yield log(
                f"✅ PRODUÇÃO DARK CONCLUÍDA! Duração final: {mins_real:02d}:{secs_real:02d} | "
                f"Arquivos salvos em: {item_out_dir}"
            )

            if auto_shutdown:
                can_sd, reason = TASK_MANAGER.can_auto_shutdown(job, had_errors=False)
                if can_sd:
                    _, msg_sd = trigger_pc_shutdown(60)
                    yield log(f"⚠️ {msg_sd}")
                else:
                    yield log(f"ℹ️ {reason}")

        except InterruptedError as exc:
            logger.warning("Fábrica Dark interrompida: %s", exc)
            yield log(f"🛑 {exc}")
        except Exception as exc:
            logger.exception("Erro fatal na Fábrica Dark: %s", exc)
            yield log(f"❌ [ERRO] Falha na Fábrica Dark: {exc}")
            raise
