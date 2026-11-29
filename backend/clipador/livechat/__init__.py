"""Chat ao vivo da Twitch durante a gravação (só leitura, anônimo): grava o chat no relógio da live e transforma
os picos em sugestões de corte. Veja docs/gravacao-contrato-v2.md, seção 3."""

from __future__ import annotations

from .service import attach_part_chat, chat_path, manager, part_messages, read_chat, register

register()

__all__ = ["attach_part_chat", "chat_path", "manager", "part_messages", "read_chat", "register"]
