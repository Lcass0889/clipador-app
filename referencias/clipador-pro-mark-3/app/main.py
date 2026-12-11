import os
import sys
from pathlib import Path

# Garante que a raiz do projeto esteja no sys.path ao executar python app/main.py
_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import gradio as gr

from app import __edition__
from app.ai_engine.model_selector import resolve_active_models
from app.ai_engine.ollama_client import (
    MODEL_CATALOG_GB,
    ensure_ollama_running,
    list_installed_models,
    pull_model_stream,
)
from app.audio_engine.tts_engine import get_voice_choices
from app.clipper.pipeline import analyze_clips_for_review, export_reviewed_clips, run_clips_pipeline
from app.core.config import (
    AGENDA_DIR,
    DARK_BG_DIR,
    DEFAULT_CORTES_DIR,
    GRADIO_HOST,
    GRADIO_PORT,
    LOCAL_VIDS_DIR,
    ensure_directories,
    load_settings,
    save_settings,
)
from app.core.hardware import detect_hardware
from app.core.logger import get_logger, read_recent_logs
from app.core.storage import (
    clear_cookies_file,
    clear_historico_action,
    get_cookies_status_text,
    handle_cookies_upload,
    load_historico_table,
    load_schedule_table,
    open_folder_in_explorer,
)
from app.core.task_manager import TASK_MANAGER, cancel_pc_shutdown
from app.dark_stories.pipeline import run_dark_story_pipeline

logger = get_logger("main")


def select_folder_dialog() -> str:
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        folder = filedialog.askdirectory(title="Escolha a pasta de destino")
        root.destroy()
        return folder if folder else str(DEFAULT_CORTES_DIR)
    except Exception:
        return str(DEFAULT_CORTES_DIR)


def _get_hw_and_models_status():
    hw = detect_hardware()
    installed = list_installed_models()
    text_m, vis_m = resolve_active_models(hw)
    inst_str = ", ".join(f"`{m}`" for m in installed) if installed else "Nenhum modelo instalado ou Ollama offline."
    md = (
        f"{hw.summary_markdown()}\n\n"
        f"**Modelos Ativos:** Texto `{text_m}` | Visão `{vis_m}`\n"
        f"**Instalados no Ollama:** {inst_str}"
    )
    return md, installed


def _save_model_prefs(text_m: str, vis_m: str, whisper_m: str) -> str:
    save_settings({
        "text_model": (text_m or "").strip(),
        "vision_model": (vis_m or "").strip(),
        "whisper_model": (whisper_m or "auto").strip(),
    })
    return "✅ Preferências de modelos salvas! Serão usadas nas próximas produções."


def _cancel_all_tasks() -> str:
    n = TASK_MANAGER.request_cancel()
    return f"🛑 Cancelamento solicitado para {n} tarefa(s) ativa(s)." if n else "ℹ️ Nenhuma tarefa em andamento para cancelar."


def create_ui() -> gr.Blocks:
    ensure_directories()
    settings = load_settings()
    hw_md, installed_models = _get_hw_and_models_status()
    catalog_choices = [f"{k} (~{v['size_gb']} GB — {v['desc']})" for k, v in MODEL_CATALOG_GB.items()]
    text_choices = ["", *dict.fromkeys([*installed_models, "qwen2.5:1.5b", "qwen2.5:3b", "qwen2.5:7b", "qwen2.5:14b", "llama3.1:8b", "gemma2:9b"])]
    vis_choices = ["", *dict.fromkeys([*installed_models, "moondream", "llama3.2-vision"])]

    with gr.Blocks(title=f"Clipador Pro — {__edition__}") as demo:
        gr.Markdown(f"# 🚀 Clipador Pro — `{__edition__}`")
        gr.Markdown(
            "Central local de produção automatizada: **Clippador com Revisão & Linha Paralela**, "
            "**Fábrica Dark Stories com Memória Narrativa & Voz Neural Offline (Kokoro/Piper)**, "
            "**FFmpeg H.264/AAC Social-Ready** e **Controle Seguro de Tarefas**."
        )

        with gr.Row():
            cancel_jobs_btn = gr.Button("🛑 Cancelar Tarefa(s) Ativa(s)", variant="stop", scale=1)
            cancel_sd_btn = gr.Button("🔌 Cancelar Desligamento do PC", scale=1)
            global_status_box = gr.Textbox(value="Pronto para produzir.", label="Status Global", interactive=False, scale=3)

        with gr.Accordion("🎨 Personalização Visual: Legendas, Marca d'Água Anti-Roubo e Desligamento", open=False):
            with gr.Row():
                with gr.Column():
                    gr.Markdown("**Estilo das Legendas**")
                    sub_style_dd = gr.Dropdown(
                        choices=[
                            "Karaokê Destaque (3 palavras)",
                            "1 Palavra por Vez (Impacto)",
                            "Frase Completa (5 palavras)",
                            "Sem Destaque de Cor",
                        ],
                        value="Karaokê Destaque (3 palavras)",
                        label="Formato da Legenda",
                    )
                    with gr.Row():
                        prim_color_picker = gr.ColorPicker(value="#FFFFFF", label="Cor Base")
                        high_color_picker = gr.ColorPicker(value="#FFFF00", label="Cor Destaque")
                    with gr.Row():
                        font_size_sl = gr.Slider(45, 110, value=74, step=2, label="Tamanho da Fonte")
                        margin_v_sl = gr.Slider(180, 900, value=420, step=20, label="Margem Inferior (9:16)")
                with gr.Column():
                    gr.Markdown("**Marca d'Água Anti-Roubo**")
                    wm_text_box = gr.Textbox(value="", placeholder="Ex: @SeuCanalOficial", label="Texto / @ da Marca d'Água")
                    wm_mode_radio = gr.Radio(
                        choices=["Desativada", "Estática (Fixa)", "Animada (Flutuante Anti-Roubo)"],
                        value="Desativada",
                        label="Comportamento",
                    )
                    wm_pos_dd = gr.Dropdown(
                        choices=["Centro (Sobre o Vídeo)", "Centro-Baixo", "Topo-Direito", "Base-Esquerda"],
                        value="Centro (Sobre o Vídeo)",
                        label="Posição (se Estática)",
                    )
                    auto_shutdown_chk = gr.Checkbox(
                        value=False,
                        label="🔌 Desligar PC automaticamente 60s após concluir (somente se tudo terminar sem erros)",
                    )

        with gr.Tabs():
            # ================================================================
            # ABA 1: CLIPPADOR AUTOMATICO
            # ================================================================
            with gr.Tab("🎬 1. Clippador Automático"):
                with gr.Row():
                    with gr.Column(scale=2):
                        source_radio = gr.Radio(
                            choices=["YouTube (Canal, Playlists ou Vídeos Avulsos)", "Vídeos Locais (Pasta Videos_Locais)", "Ambos"],
                            value="YouTube (Canal, Playlists ou Vídeos Avulsos)",
                            label="Origem dos Vídeos",
                        )
                        style_radio = gr.Radio(
                            choices=[
                                "Livestream / Gameplay Bruta (Curadoria por energia, humor e clímax)",
                                "Vídeo Editado / Canal Geral (Curadoria por histórias, piadas e ganchos)",
                            ],
                            value="Livestream / Gameplay Bruta (Curadoria por energia, humor e clímax)",
                            label="Tipo de Conteúdo",
                        )
                        yt_input = gr.Textbox(
                            label="Links do YouTube (Um por linha)",
                            placeholder="https://www.youtube.com/@SeuCanal/videos\nhttps://www.youtube.com/watch?v=...",
                            lines=3,
                        )
                        kw_input = gr.Textbox(label="Palavras-chave / Bordões Opcionais", value="")
                        with gr.Row():
                            skip_hist_chk = gr.Checkbox(label="Ignorar histórico", value=False, scale=1)
                            parallel_chk = gr.Checkbox(label="⚡ Linha Paralela (pré-baixa próximo)", value=True, scale=2)
                            whisper_lang_dd = gr.Dropdown(choices=["pt", "en", "es", "auto"], value="pt", label="Idioma Áudio", scale=1)
                            clear_hist_btn = gr.Button("🧹 Limpar Hist.", scale=1)

                    with gr.Column(scale=2):
                        with gr.Row():
                            out_dir_box = gr.Textbox(value=str(DEFAULT_CORTES_DIR), label="Pasta de Destino", scale=3)
                            browse_btn = gr.Button("📂 Escolher", scale=1)
                            open_dir_btn = gr.Button("↗️ Abrir", scale=1)
                        open_local_vids_btn = gr.Button(f"📁 Abrir Pasta Videos_Locais ({LOCAL_VIDS_DIR.name})")
                        webcam_radio = gr.Radio(
                            choices=["Automático (Detecta Webcam e coloca no topo)", "Padrão (Sem recorte de Webcam)"],
                            value="Automático (Detecta Webcam e coloca no topo)",
                            label="Modo Facecam / Split-Screen",
                        )
                        bg_radio = gr.Radio(
                            choices=["Vídeo Duplicado com Blur", "Fundo Preto"],
                            value="Vídeo Duplicado com Blur",
                            label="Fundo (sem Webcam)",
                        )
                        with gr.Row():
                            max_clips_sl = gr.Slider(0, 25, value=10, step=1, label="Máx. cortes/vídeo (0 = livre)")
                            cd_sl = gr.Slider(0, 30, value=5, step=1, label="Pausa YouTube (min)")

                with gr.Accordion("🔐 Cookies do YouTube (Opcional)", open=False):
                    with gr.Row():
                        cookies_up = gr.File(label="Enviar cookies.txt", file_types=[".txt"], scale=2)
                        cookies_st = gr.Textbox(value=get_cookies_status_text, label="Status", interactive=False, scale=3)
                        del_cookies_btn = gr.Button("🗑️ Remover", scale=1)

                with gr.Row():
                    analyze_rev_btn = gr.Button("🔍 1. Analisar e Revisar Cortes (Antes de Exportar)", variant="secondary", size="lg")
                    start_clips_btn = gr.Button("🚀 2. Iniciar Linha de Produção Automática", variant="primary", size="lg")

                review_state = gr.State({"items": []})
                with gr.Accordion("✂️ Revisão de Cortes Detectados (Edite ou desmarque antes de exportar)", open=True):
                    review_df = gr.Dataframe(
                        headers=["Aprovar", "Origem", "Início (s)", "Fim (s)", "Duração", "Categoria", "Nota", "Título", "Headline", "Motivo"],
                        datatype=["bool", "str", "number", "number", "number", "str", "number", "str", "str", "str"],
                        interactive=True,
                        label="Cortes Candidatos",
                    )
                    export_rev_btn = gr.Button("✅ Exportar Somente Cortes Aprovados da Tabela", variant="primary")

                logs_clips = gr.Textbox(label="Progresso em Tempo Real (Clippador)", lines=12, interactive=False)
                gal_clips = gr.Gallery(label="🎞️ Prévia dos Cortes Gerados", columns=4, height=360)

            # ================================================================
            # ABA 2: FABRICA DARK STORIES
            # ================================================================
            with gr.Tab("👻 2. Fábrica Dark Stories (16:9 + 9:16)"):
                gr.Markdown(
                    "Gera histórias fictícias originais (inspiradas no formato de relatos) com **Memória Narrativa entre capítulos**, "
                    "**controle de duração real por WPM + verificação de áudio**, **Voz Neural Local (Kokoro/Piper)**, "
                    "**Vídeo Completo 16:9** e **Cortes de Cliffhanger 9:16** selecionados por tensão e reviravoltas."
                )
                with gr.Row():
                    with gr.Column():
                        niche_dd = gr.Dropdown(
                            choices=[
                                "Dramas Familiares Profundos, Traições e Reviravoltas (Ficção estilo Reddit)",
                                "Thrillers Psicológicos, Stalkers e Mistérios Urbanos",
                                "Mistérios Históricos, Desaparecimentos e Casos Obscuros",
                                "Vinganças Corporativas, Segredos de Empresa e Justiça",
                            ],
                            value="Dramas Familiares Profundos, Traições e Reviravoltas (Ficção estilo Reddit)",
                            label="Gênero / Nicho da História",
                        )
                        custom_topic_box = gr.Textbox(
                            label="Premissa / Ideia Específica (Opcional)",
                            placeholder="Ex: Herdei a casa isolada do meu avô e encontrei fitas gravadas com a minha própria voz...",
                            lines=2,
                        )
                        voice_dd = gr.Dropdown(
                            choices=get_voice_choices(),
                            value=get_voice_choices()[0],
                            label="Voz da Narração (Local Offline recomendado ou Online)",
                        )
                        with gr.Row():
                            tts_speed_sl = gr.Slider(0.85, 1.35, value=1.12, step=0.02, label="Velocidade da Voz")
                            online_fb_chk = gr.Checkbox(value=True, label="Permitir Edge-TTS (Online) como fallback se TTS local falhar")
                    with gr.Column():
                        target_mins_sl = gr.Slider(5, 45, value=20, step=1, label="Duração Alvo da História (minutos)")
                        cliff_cuts_sl = gr.Slider(0, 10, value=5, step=1, label="Cortes Verticais de Cliffhanger (9:16)")
                        dark_out_box = gr.Textbox(value=str(DEFAULT_CORTES_DIR), label="Pasta de Destino")
                        open_dark_bg_btn = gr.Button("📁 Abrir Pasta Fundos_Dark (vídeos de fundo)")

                start_dark_btn = gr.Button("🔥 PRODUZIR HISTÓRIA COMPLETA (16:9) + CORTES DE CLIFFHANGER (9:16)", variant="primary", size="lg")
                logs_dark = gr.Textbox(label="Progresso Fábrica Dark", lines=12, interactive=False)
                gal_dark = gr.Gallery(label="🎞️ Prévia dos Cortes Gerados", columns=4, height=360)

            # ================================================================
            # ABA 3: AGENDAMENTO & PUBLICACAO
            # ================================================================
            with gr.Tab("📅 3. Agendamento & Publicação"):
                with gr.Row():
                    refresh_sched_btn = gr.Button("🔄 Atualizar Calendário")
                    open_agenda_btn = gr.Button("📊 Abrir Pasta Agendamentos (CSV)")
                    yt_studio_btn = gr.Button("▶️ YouTube Studio")
                    tiktok_btn = gr.Button("🎵 TikTok Studio")
                    insta_btn = gr.Button("📸 Meta Business (Reels)")

                sched_table = gr.Dataframe(
                    headers=["Data Programada", "Horário", "Plataformas", "Título", "Descrição e Hashtags"],
                    value=load_schedule_table,
                    interactive=False,
                )

            # ================================================================
            # ABA 4: HARDWARE, MODELOS & CONFIGURACOES
            # ================================================================
            with gr.Tab("⚙️ 4. Hardware, Modelos & IA"):
                hw_status_md = gr.Markdown(value=hw_md)
                refresh_hw_btn = gr.Button("🔄 Reavaliar Hardware & Modelos Instalados")

                with gr.Row():
                    text_model_dd = gr.Dropdown(
                        choices=text_choices,
                        value=settings.get("text_model", ""),
                        allow_custom_value=True,
                        label="Modelo de Texto Manual (vazio = Automático por Hardware)",
                    )
                    vis_model_dd = gr.Dropdown(
                        choices=vis_choices,
                        value=settings.get("vision_model", ""),
                        allow_custom_value=True,
                        label="Modelo de Visão Manual (vazio = Automático por Hardware)",
                    )
                    whisper_model_dd = gr.Dropdown(
                        choices=["auto", "tiny", "base", "small", "medium", "large-v3"],
                        value=settings.get("whisper_model", "auto"),
                        label="Modelo Faster-Whisper",
                    )
                save_prefs_btn = gr.Button("💾 Salvar Preferências de Modelos", variant="primary")
                prefs_status = gr.Textbox(label="Status Preferências", interactive=False)

                gr.Markdown("### ⬇️ Baixar Modelos Ollama (com verificação de espaço em disco)")
                with gr.Row():
                    pull_model_dd = gr.Dropdown(choices=catalog_choices, value=catalog_choices[1], allow_custom_value=True, label="Catálogo de Modelos", scale=3)
                    confirm_large_chk = gr.Checkbox(value=False, label="Confirmo o download mesmo se > 4 GB", scale=2)
                    pull_btn = gr.Button("⬇️ Baixar Modelo", scale=1)
                pull_status_box = gr.Textbox(label="Progresso do Download", interactive=False)

            # ================================================================
            # ABA 5: HISTORICO, TAREFAS & LOGS
            # ================================================================
            with gr.Tab("📜 5. Histórico, Tarefas & Logs"):
                with gr.Row():
                    refresh_tasks_btn = gr.Button("🔄 Atualizar Tarefas & Histórico")
                    refresh_logs_btn = gr.Button("📄 Recarregar Logs do Sistema")
                    open_logs_btn = gr.Button("📁 Abrir Pasta Logs")

                tasks_df = gr.Dataframe(
                    headers=["Job ID", "Módulo", "Nome", "Status", "Progresso", "Etapa Atual", "Duração"],
                    value=TASK_MANAGER.list_jobs_summary,
                    interactive=False,
                    label="Gerenciador de Tarefas da Sessão",
                )
                hist_df = gr.Dataframe(
                    headers=["Data", "Módulo", "Título", "Arquivos Gerados", "Pasta"],
                    value=load_historico_table,
                    interactive=False,
                    label="Histórico de Produções Concluídas",
                )
                sys_logs_box = gr.Textbox(value=read_recent_logs, label="Logs de Diagnóstico (logs/clipador_mark3.log)", lines=14, interactive=False)

        # Eventos Globais
        cancel_jobs_btn.click(fn=_cancel_all_tasks, outputs=global_status_box)
        cancel_sd_btn.click(fn=cancel_pc_shutdown, outputs=global_status_box)

        # Eventos Aba 1
        cookies_up.change(fn=handle_cookies_upload, inputs=cookies_up, outputs=cookies_st)
        del_cookies_btn.click(fn=clear_cookies_file, outputs=cookies_st)
        clear_hist_btn.click(fn=clear_historico_action, outputs=logs_clips)
        browse_btn.click(fn=select_folder_dialog, outputs=out_dir_box)
        open_dir_btn.click(fn=open_folder_in_explorer, inputs=out_dir_box, outputs=global_status_box)
        open_local_vids_btn.click(fn=lambda: open_folder_in_explorer(str(LOCAL_VIDS_DIR)), outputs=global_status_box)

        analyze_rev_btn.click(
            fn=analyze_clips_for_review,
            inputs=[source_radio, style_radio, yt_input, kw_input, max_clips_sl, skip_hist_chk, whisper_lang_dd],
            outputs=[logs_clips, review_df, review_state],
        )
        export_rev_btn.click(
            fn=export_reviewed_clips,
            inputs=[
                review_df, review_state, style_radio, out_dir_box, bg_radio, webcam_radio,
                sub_style_dd, prim_color_picker, high_color_picker, font_size_sl, margin_v_sl,
                wm_text_box, wm_mode_radio, wm_pos_dd, auto_shutdown_chk,
            ],
            outputs=[logs_clips, gal_clips],
        )
        start_clips_btn.click(
            fn=run_clips_pipeline,
            inputs=[
                source_radio, style_radio, yt_input, kw_input, out_dir_box,
                cd_sl, parallel_chk, bg_radio, webcam_radio, max_clips_sl, skip_hist_chk, whisper_lang_dd,
                sub_style_dd, prim_color_picker, high_color_picker, font_size_sl, margin_v_sl,
                wm_text_box, wm_mode_radio, wm_pos_dd, auto_shutdown_chk,
            ],
            outputs=[logs_clips, gal_clips],
        )

        # Eventos Aba 2
        open_dark_bg_btn.click(fn=lambda: open_folder_in_explorer(str(DARK_BG_DIR)), outputs=global_status_box)
        start_dark_btn.click(
            fn=run_dark_story_pipeline,
            inputs=[
                niche_dd, custom_topic_box, voice_dd, target_mins_sl, cliff_cuts_sl, dark_out_box,
                tts_speed_sl, online_fb_chk,
                sub_style_dd, prim_color_picker, high_color_picker, font_size_sl, margin_v_sl,
                wm_text_box, wm_mode_radio, wm_pos_dd, auto_shutdown_chk,
            ],
            outputs=[logs_dark, gal_dark],
        )

        # Eventos Aba 3
        open_agenda_btn.click(fn=lambda: open_folder_in_explorer(str(AGENDA_DIR)), outputs=global_status_box)
        refresh_sched_btn.click(fn=load_schedule_table, outputs=sched_table)
        yt_studio_btn.click(fn=None, js="() => window.open('https://studio.youtube.com', '_blank')")
        tiktok_btn.click(fn=None, js="() => window.open('https://www.tiktok.com/tiktokstudio/upload', '_blank')")
        insta_btn.click(fn=None, js="() => window.open('https://business.facebook.com/latest/reels_composer', '_blank')")

        # Eventos Aba 4
        refresh_hw_btn.click(fn=lambda: _get_hw_and_models_status()[0], outputs=hw_status_md)
        save_prefs_btn.click(fn=_save_model_prefs, inputs=[text_model_dd, vis_model_dd, whisper_model_dd], outputs=prefs_status)
        pull_btn.click(
            fn=lambda sel, conf: (yield from pull_model_stream(sel.split(" (")[0].strip(), conf)),
            inputs=[pull_model_dd, confirm_large_chk],
            outputs=pull_status_box,
        )

        # Eventos Aba 5
        refresh_tasks_btn.click(fn=lambda: (TASK_MANAGER.list_jobs_summary(), load_historico_table()), outputs=[tasks_df, hist_df])
        refresh_logs_btn.click(fn=read_recent_logs, outputs=sys_logs_box)
        open_logs_btn.click(fn=lambda: open_folder_in_explorer(str(Path(_PROJECT_ROOT) / "logs")), outputs=global_status_box)

    return demo


if __name__ == "__main__":
    ensure_directories()
    ensure_ollama_running()
    app_ui = create_ui()
    logger.info("Iniciando Clipador Pro Mark 3.0 em http://%s:%d", GRADIO_HOST, GRADIO_PORT)
    app_ui.queue(default_concurrency_limit=2).launch(
        server_name=GRADIO_HOST,
        server_port=GRADIO_PORT,
        inbrowser=False,
    )
