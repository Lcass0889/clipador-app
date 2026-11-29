# Código e ideias de terceiros

## OpenShorts — github.com/mutonby/openshorts

`clipador/twitch.py` adapta as funções `parse_vod_id`, `parse_helix_duration`, `shift_clips` e a busca de clipes na
API Helix de `twitch_signals.py`, e a ideia de reservar vagas aos momentos mais clipados pelo público.

## AutoClip — github.com/artbyjazi/autoclip

Ideias reimplementadas (sem cópia de código): a IA cita posições numeradas da transcrição em vez de calcular
segundos (`pipeline/highlights.py`), usado em `clipador/ai/selection.py`; e o caminho do recorte nunca interpola
atravessando um corte de cena (`pipeline/reframe/scenes.py`), usado em `clipador/media/reframe.py`.

---

Ambos sob a licença MIT:

```
MIT License

Copyright (c) 2024 OpenShorts
Copyright (c) 2026 Jad Ghazi (AutoClip)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
