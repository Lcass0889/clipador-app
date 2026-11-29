"""Gera uma "live" sintetica de teste (sem material de terceiros) e o chat dela, para validar os cortes de live.

- Imagem 1920x1080: gameplay procedural com HUD, camera do streamer fixa no canto (rosto desenhado), alerta de
  inscrito e um quadro de chat no overlay, como numa live de verdade.
- Audio: falas em PT-BR pela voz do Windows (SAPI), com um momento calmo que so o chat acha engracado, um grito
  de raiva e uma jogada forte.
- Chat no formato do TwitchDownloader (JSON), com picos de "KEKW"/"KKKK" alguns segundos depois dos momentos.

Uso:  python scripts/make_live_test.py [pasta de saida]
Saida: live_teste.mp4 e live_teste_chat.json
"""

from __future__ import annotations

import json
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "backend" / "assets" / "fonts" / "Poppins-ExtraBold.ttf"
DURATION = 420.0
CAM = (1420, 640, 460, 400)  # x, y, largura, altura da camera no quadro da live

# (inicio, fala, 0 calmo / 1 forte)
LINES: list[tuple[float, str, int]] = [
    (3.0, "Boa noite chat, bora pra mais uma live. Hoje é ranqueada até subir.", 0),
    (14.0, "Deixa eu ajeitar aqui o volume do jogo que tá muito alto.", 0),
    (28.0, "Primeira partida, vamos com calma, pegando os itens do lado esquerdo.", 0),
    (45.0, "Chat, alguém sabe se esse mapa novo vale a pena?", 0),
    (62.0, "Olha esse cara parado ali, ele não me viu.", 0),
    (71.0, "Agora! Um, dois, três! Que jogada absurda! Pegou todo mundo!", 1),
    (84.0, "Eu não acredito nisso, o time inteiro caiu em cinco segundos.", 1),
    (110.0, "Bom, vou contar uma coisa pra vocês. Ontem eu fui no mercado de pijama.", 0),
    (121.0, "E a moça do caixa perguntou se eu tava indo dormir ou acordando.", 0),
    (130.0, "Eu falei que tava fazendo os dois ao mesmo tempo. Ela não riu.", 0),
    (160.0, "Vamos lá, segunda partida, foco agora.", 0),
    (182.0, "Tem gente vindo pela direita, cuidado.", 0),
    (196.0, "Não! Não! De novo não! Eu caí do mapa outra vez! Que raiva!", 1),
    (209.0, "Eu juro que eu sei jogar esse jogo, chat. Juro.", 0),
    (240.0, "Valeu pelo inscrito, seja bem-vindo à live.", 0),
    (262.0, "Dica pra quem tá começando: sempre recarrega antes de entrar na sala.", 0),
    (276.0, "Isso evita ficar sem munição no meio da troca de tiros.", 0),
    (300.0, "Ficou tudo quieto. Não tô ouvindo nenhum passo.", 0),
    (316.0, "Ai! Que susto! Ele tava parado atrás da porta me esperando!", 1),
    (340.0, "Última rodada, se ganhar a gente sobe de patente.", 0),
    (360.0, "Falta um. Vai, vai, vai! Ganhamos! Subimos!", 1),
    (380.0, "Valeu demais chat, amanhã tem mais. Até a próxima.", 0),
]
# momentos e o que o chat faz depois deles (inicio do pico, duracao, mensagens, texto)
CHAT_SPIKES = [
    (74.0, 9.0, 90, ["POGGERS", "QUE ISSO", "absurdo", "WWWWW", "insano"]),
    (134.0, 10.0, 140, ["KEKW", "KKKKKKKKKKK", "KKKKKK", "OMEGALUL", "kkkkkkk pijama"]),  # fala calma, chat rindo
    (199.0, 8.0, 110, ["KEKW", "KKKKKKKK", "LUL", "de novo kkkkk", "OMEGALUL"]),
    (318.0, 7.0, 70, ["monkaS", "KKKKK", "pulou da cadeira", "😱", "KEKW"]),
    (364.0, 8.0, 80, ["GG", "WWWW", "subiu!!!", "POG", "GGGG"]),
]
ACTION = [(70.0, 80.0), (194.0, 200.0), (315.0, 320.0), (358.0, 366.0)]
SFX = [(71.5, "boom"), (72.6, "boom"), (73.8, "boom"), (197.0, "fall"), (316.0, "scream"), (362.0, "boom")]


def run(cmd: list[str], **kw) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr[-3000:])
        raise SystemExit(f"falhou: {' '.join(cmd[:6])} ...")


def synth_speech(tmp: Path) -> list[Path]:
    script = tmp / "tts.ps1"
    rows = []
    for i, (_, text, strong) in enumerate(LINES):
        safe = text.replace("'", "''")
        rows.append(f"Say '{safe}' '{(tmp / f'line{i:02d}.wav').as_posix()}' {2 if strong else 0}")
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


def build_chat(out: Path) -> None:
    rng = random.Random(42)
    normal = ["salve", "boa noite", "eae", "joga muito", "qual a sens?", "lag?", "primeira vez aqui", "bora",
              "que mapa é esse", "hidrata", "salve do RJ", "volume ok", "kk", "boa"]
    comments = []
    t = 0.0
    while t < DURATION:
        t += rng.expovariate(1 / 2.2)  # ~27 mensagens por minuto fora dos picos
        comments.append((t, rng.choice(normal)))
    for start, dur, n, pool in CHAT_SPIKES:
        for _ in range(n):
            comments.append((start + rng.random() * dur, rng.choice(pool)))
    comments.sort()
    data = {"FileInfo": {"Version": {"Major": 1}}, "video": {"title": "Live de teste", "duration": DURATION},
            "comments": [{"_id": str(i), "content_offset_seconds": round(t, 3),
                          "commenter": {"display_name": f"user{i % 97}"}, "message": {"body": body}}
                         for i, (t, body) in enumerate(comments) if t < DURATION]}
    out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def build(out_dir: Path) -> None:
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    out = out_dir / "live_teste.mp4"
    with tempfile.TemporaryDirectory(prefix="clipador_live_") as td:
        tmp = Path(td)
        shutil.copy(FONT, tmp / "font.ttf")
        wavs = synth_speech(tmp)
        inputs: list[str] = []
        filters: list[str] = []
        labels: list[str] = []
        for i, (wav, (start, _, strong)) in enumerate(zip(wavs, LINES)):
            inputs += ["-i", str(wav)]
            filters.append(f"[{i}:a]aresample=48000,volume={2.0 if strong else 1.0},adelay={int(start * 1000)}:all=1[v{i}]")
            labels.append(f"[v{i}]")
        sfx_defs = {
            "boom": "sine=f=58:d=0.9,volume=3.2,afade=t=out:st=0.05:d=0.85",
            "fall": "sine=f=900:d=1.2,asetrate=48000*0.6,aresample=48000,volume=1.6,afade=t=out:st=0.2:d=1.0",
            "scream": "anoisesrc=d=0.8:c=white:a=0.9,highpass=f=1200,afade=t=out:st=0.1:d=0.7",
        }
        for j, (t, kind) in enumerate(SFX):
            filters.append(f"{sfx_defs[kind]},aresample=48000,adelay={int(t * 1000)}:all=1[s{j}]")
            labels.append(f"[s{j}]")
        filters.append(f"anoisesrc=d={DURATION}:c=brown:a=0.02,aresample=48000[bed]")
        labels.append("[bed]")
        filters.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=longest,"
                       f"atrim=0:{DURATION},alimiter=limit=0.95[aout]")
        audio = tmp / "audio.wav"
        run([ffmpeg, "-y", *inputs, "-filter_complex", ";".join(filters), "-map", "[aout]", "-ar", "48000", "-ac", "2",
             str(audio)])

        act = "+".join(f"between(t,{a},{b})" for a, b in ACTION)
        x_expr = f"(820+560*sin(t/9))-70+({act})*40*sin(t*31)"
        y_expr = f"(500+160*sin(t/5.3))-70+({act})*30*cos(t*27)"
        cx, cy, cw, ch = CAM
        # rosto da camera: cabeca que balanca de leve e pula nos momentos fortes
        bob = f"({act})*18*sin(t*20)+4*sin(t*1.7)"
        vf = (
            f"gradients=s=1920x1080:r=30:d={DURATION}:c0=0x10203a:c1=0x1d5a4a:c2=0x3a1d5a:n=3:speed=0.004[bg];"
            f"testsrc2=s=1920x1080:r=30:d={DURATION},hue=s=1.2,format=yuva420p,colorchannelmixer=aa=0.5[fx];"
            f"color=c=0xffd23f:s=140x140:r=30:d={DURATION},drawbox=x=50:y=50:w=40:h=40:color=0xd7263d:t=fill[alvo];"
            f"color=c=0x2b2f3a:s={cw}x{ch}:r=30:d={DURATION},"
            f"drawbox=x=0:y=0:w={cw}:h={ch}:color=0x9146ff:t=8[cam];"
            f"color=c=0xf1c27d:s=200x240:r=30:d={DURATION},"
            "drawbox=x=50:y=80:w=26:h=26:color=0x222222:t=fill,drawbox=x=124:y=80:w=26:h=26:color=0x222222:t=fill,"
            "drawbox=x=70:y=160:w=60:h=16:color=0xa0303a:t=fill[face];"
            f"[bg][fx]overlay=enable='{act}'[v0];"
            f"[v0][alvo]overlay=x='{x_expr}':y='{y_expr}':eval=frame[v1];"
            f"[v1][cam]overlay={cx}:{cy}[v2];"
            f"[v2][face]overlay=x={cx + cw // 2 - 100}:y='{cy + 90}+{bob}':eval=frame[v3];"
            "[v3]drawbox=x=40:y=960:w=420:h=80:color=0x000000@0.55:t=fill,"
            "drawtext=fontfile=font.ttf:text='VIDA 100':x=60:y=978:fontsize=44:fontcolor=white,"
            "drawbox=x=810:y=24:w=300:h=70:color=0x000000@0.55:t=fill,"
            "drawtext=fontfile=font.ttf:text='PLACAR 3 - 1':x=830:y=40:fontsize=38:fontcolor=white,"
            "drawbox=x=1600:y=30:w=280:h=280:color=0x0b3d2e@0.8:t=fill,"
            "drawtext=fontfile=font.ttf:text='MAPA':x=1690:y=150:fontsize=30:fontcolor=white,"
            # quadro de chat do overlay e alerta de inscrito (elementos tipicos de live)
            "drawbox=x=30:y=330:w=330:h=520:color=0x000000@0.45:t=fill,"
            "drawtext=fontfile=font.ttf:text='CHAT':x=50:y=345:fontsize=26:fontcolor=white@0.8,"
            "drawbox=x=700:y=180:w=520:h=90:color=0x9146ff@0.9:t=fill:enable='between(t,238,244)',"
            "drawtext=fontfile=font.ttf:text='NOVO INSCRITO!':x=760:y=200:fontsize=46:fontcolor=white:"
            "enable='between(t,238,244)',format=yuv420p[vout]"
        )
        run([ffmpeg, "-y", "-i", str(audio), "-filter_complex", vf, "-map", "[vout]", "-map", "0:a",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-c:a", "aac", "-b:a", "160k",
             "-t", str(DURATION), "-movflags", "+faststart", str(out)], cwd=tmp)
    build_chat(out_dir / "live_teste_chat.json")
    print(f"Live de teste: {out}\nChat: {out_dir / 'live_teste_chat.json'}")
    print(f"Camera no quadro (normalizada): x={CAM[0] / 1920:.3f} y={CAM[1] / 1080:.3f} "
          f"w={CAM[2] / 1920:.3f} h={CAM[3] / 1080:.3f}")


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "teste"
    folder.mkdir(parents=True, exist_ok=True)
    build(folder.resolve())
