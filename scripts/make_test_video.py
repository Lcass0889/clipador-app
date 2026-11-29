"""Gera um video de teste sintetico (sem material de terceiros) para validar o fluxo completo.

- Imagem: "gameplay" procedural 1920x1080 com HUD fixo e um alvo que se move na horizontal.
- Audio: narracao em PT-BR pela voz do Windows (SAPI) + efeitos sintetizados nos momentos fortes.

Uso:  python scripts/make_test_video.py [saida.mp4]
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "backend" / "assets" / "fonts" / "Poppins-ExtraBold.ttf"

# (inicio em segundos, fala, intensidade do momento: 0 calmo, 1 forte)
LINES: list[tuple[float, str, int]] = [
    (2.0, "Fala galera, bem-vindos a mais uma partida. Hoje a gente vai tentar subir de patente.", 0),
    (10.0, "Vou começar pegando os recursos aqui do lado esquerdo do mapa, com calma.", 0),
    (19.0, "Tem um inimigo vindo ali pela direita, deixa eu me esconder atrás da parede.", 0),
    (28.0, "Espera, espera, ele não me viu ainda.", 0),
    (34.0, "Agora! Meu Deus, olha isso! Três de uma vez só! Que jogada absurda!", 1),
    (44.0, "Eu não acredito que isso deu certo, o time inteiro caiu.", 1),
    (58.0, "Bom, agora vou atravessar a ponte para pegar o baú.", 0),
    (66.0, "É só pular aqui e pronto.", 0),
    (71.0, "Não, não, não! Caí do mapa de novo! Que vergonha, gente.", 1),
    (80.0, "Eu juro que eu sei jogar esse jogo.", 0),
    (95.0, "Dica rápida: sempre recarregue a arma antes de entrar em uma sala fechada.", 0),
    (103.0, "Isso evita que você fique sem munição no meio da troca de tiros e salva a sua partida.", 0),
    (118.0, "Agora ficou tudo muito quieto. Não estou ouvindo nenhum passo.", 0),
    (132.0, "Tem alguma coisa atrás daquela porta.", 0),
    (139.0, "Ai! Que susto! Ele estava parado me esperando!", 1),
    (150.0, "Certo, última rodada. Se eu ganhar essa, a gente sobe de patente.", 0),
    (160.0, "Faltam dois. Falta um. Vai, vai, vai!", 1),
    (168.0, "Ganhamos! Subimos de patente! Valeu demais por assistir, até a próxima.", 1),
]
DURATION = 180.0
# Janelas de acao intensa na imagem (inicio, fim)
ACTION = [(34.0, 42.0), (71.0, 75.0), (139.0, 143.0), (160.0, 170.0)]
# Efeitos sonoros fortes (tempo, tipo)
SFX = [(34.6, "boom"), (36.0, "boom"), (37.2, "boom"), (72.0, "fall"), (139.0, "scream"), (167.5, "boom")]


def run(cmd: list[str], **kw) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr[-3000:])
        raise SystemExit(f"falhou: {' '.join(cmd[:6])} ...")


def synth_speech(tmp: Path) -> list[Path]:
    """Sintetiza cada fala com a voz pt-BR instalada no Windows."""
    script = tmp / "tts.ps1"
    rows = []
    for i, (_, text, strong) in enumerate(LINES):
        rate = 2 if strong else 0
        safe = text.replace("'", "''")
        rows.append(f"Say '{safe}' '{(tmp / f'line{i:02d}.wav').as_posix()}' {rate}")
    script.write_text(
        "Add-Type -AssemblyName System.Speech\n"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
        "$v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -eq 'pt-BR' } | Select-Object -First 1\n"
        "if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }\n"
        "function Say($text, $path, $rate) { $s.Rate = $rate; $s.SetOutputToWaveFile($path); $s.Speak($text); $s.SetOutputToNull() }\n"
        + "\n".join(rows) + "\n",
        encoding="utf-8-sig",
    )
    run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)])
    return [tmp / f"line{i:02d}.wav" for i in range(len(LINES))]


def build(out: Path) -> None:
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    with tempfile.TemporaryDirectory(prefix="clipador_test_") as td:
        tmp = Path(td)
        shutil.copy(FONT, tmp / "font.ttf")
        wavs = synth_speech(tmp)

        # ---------------- audio
        inputs: list[str] = []
        filters: list[str] = []
        labels: list[str] = []
        for i, (wav, (start, _, strong)) in enumerate(zip(wavs, LINES)):
            inputs += ["-i", str(wav)]
            gain = 1.9 if strong else 1.0
            filters.append(f"[{i}:a]aresample=48000,volume={gain},adelay={int(start * 1000)}:all=1[v{i}]")
            labels.append(f"[v{i}]")
        n = len(wavs)
        sfx_defs = {
            "boom": "sine=f=58:d=0.9,volume=3.2,afade=t=out:st=0.05:d=0.85",
            "fall": "sine=f=900:d=1.2,asetrate=48000*0.6,aresample=48000,volume=1.6,afade=t=out:st=0.2:d=1.0",
            "scream": "anoisesrc=d=0.8:c=white:a=0.9,highpass=f=1200,afade=t=out:st=0.1:d=0.7",
        }
        for j, (t, kind) in enumerate(SFX):
            filters.append(f"{sfx_defs[kind]},aresample=48000,adelay={int(t * 1000)}:all=1[s{j}]")
            labels.append(f"[s{j}]")
        # ruido de fundo leve (ambiente do jogo)
        filters.append(f"anoisesrc=d={DURATION}:c=brown:a=0.02,aresample=48000[bed]")
        labels.append("[bed]")
        filters.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=longest,"
                       f"atrim=0:{DURATION},alimiter=limit=0.95[aout]")
        audio = tmp / "audio.wav"
        run([ffmpeg, "-y", *inputs, "-filter_complex", ";".join(filters), "-map", "[aout]",
             "-ar", "48000", "-ac", "2", str(audio)])
        assert n == len(LINES)

        # ---------------- video
        action_expr = "+".join(f"between(t,{a},{b})" for a, b in ACTION)
        # alvo: anda devagar da esquerda para a direita e volta; nas janelas de acao treme rapido
        x_expr = f"(960+620*sin(t/9))-70+({action_expr})*40*sin(t*31)"
        y_expr = f"(540+160*sin(t/5.3))-70+({action_expr})*30*cos(t*27)"
        vf = (
            f"gradients=s=1920x1080:r=30:d={DURATION}:c0=0x10203a:c1=0x1d5a4a:c2=0x3a1d5a:n=3:speed=0.004[bg];"
            f"testsrc2=s=1920x1080:r=30:d={DURATION},hue=s=1.2,format=yuva420p,colorchannelmixer=aa=0.55[fx];"
            # alvo: quadrado amarelo com miolo vermelho (o overlay aceita expressoes com o tempo)
            f"color=c=0xffd23f:s=140x140:r=30:d={DURATION},drawbox=x=50:y=50:w=40:h=40:color=0xd7263d:t=fill[alvo];"
            f"[bg][fx]overlay=enable='{action_expr}'[v0];"
            f"[v0][alvo]overlay=x='{x_expr}':y='{y_expr}':eval=frame[v1];"
            # HUD fixo: vida (canto inferior esquerdo), placar (topo), minimapa (canto superior direito)
            "[v1]drawbox=x=40:y=960:w=420:h=80:color=0x000000@0.55:t=fill,"
            "drawtext=fontfile=font.ttf:text='VIDA 100':x=60:y=978:fontsize=44:fontcolor=white,"
            "drawbox=x=810:y=24:w=300:h=70:color=0x000000@0.55:t=fill,"
            "drawtext=fontfile=font.ttf:text='PLACAR 3 - 1':x=830:y=40:fontsize=38:fontcolor=white,"
            "drawbox=x=1600:y=30:w=280:h=280:color=0x0b3d2e@0.8:t=fill,"
            "drawbox=x=1600:y=30:w=280:h=280:color=white@0.8:t=4,"
            "drawtext=fontfile=font.ttf:text='MAPA':x=1690:y=150:fontsize=30:fontcolor=white,"
            "drawbox=x=955:y=535:w=10:h=10:color=white:t=fill,format=yuv420p[vout]"
        )
        run([ffmpeg, "-y", "-i", str(audio), "-filter_complex", vf, "-map", "[vout]", "-map", "0:a",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-b:a", "160k",
             "-t", str(DURATION), "-movflags", "+faststart", str(out)], cwd=tmp)
    print(f"Vídeo de teste criado: {out}")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "teste" / "gameplay_teste.mp4"
    target.parent.mkdir(parents=True, exist_ok=True)
    build(target.resolve())
