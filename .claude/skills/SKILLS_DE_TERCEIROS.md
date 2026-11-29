# Skills de terceiros instaladas a mao

Auditadas linha a linha em 17/11/2026 (12 auditores; nada malicioso). Copiadas da versao exata abaixo, nao pelo `npx skills add`, por isso nao estao no `skills-lock.json`. Cada SKILL.md tem uma "Nota do Clipador" no topo que prevalece sobre o texto original.

| Skill | Origem | Commit | Fora da instalacao |
|---|---|---|---|
| clip-hunter | github.com/levizdev/clip-hunter | `aa512e2580cd3142168bd0f18980916e0cd1a32b` | - |
| livestream-to-clips | github.com/0xsline/openchatcut | `f96502a18e65a09c19324b10feb671bb505056bd` | - |
| stream-highlight-scoring | github.com/changan1995/randomaiskills | `ea5a634951fd3daad96a99ab053212597226a0f3` | - |
| ffmpeg-hardware-acceleration | github.com/josiahsiegel/claude-plugin-marketplace | `5a1b1123b9e50aa9a66a61005ca6fe012cc7442d` | - |
| media-capture-device-contracts | github.com/voidmatcha/frontend-niche-skills | `53c0e2d2b7e1769eafef3aa0d4f60269da2ee468` | tests/, agents/, evals/ |
| python-subprocess-and-concurrency | github.com/agentmemoir/skills | `a5270e6eb2e294a558c28c851ef03f382eb94e0f` | scripts/ |
| desktop-security-electron | github.com/agents-inc/skills | `845a1f2833eedc494bb82e3172710c06cab547a1` | - |

**Nao instalada:** `earshot` (leonxlnx/earshot). O SKILL.md e inofensivo, mas so funciona com o pacote Python `earshot`, que nao foi auditado, manda registrar um servidor MCP na configuracao global (`--scope user`) e tem integracao opcional que envia audio ao Google Gemini.
