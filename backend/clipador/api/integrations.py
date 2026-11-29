"""Formulario de chaves e ajustes do painel (docs/desktop-contrato.md, secao 4.2).

Le e grava o arquivo de configuracao sem nunca devolver um segredo ao navegador.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StrictFloat, StrictInt

from .. import settings_store
from ..security import get_current_user

router = APIRouter(prefix="/api/settings", tags=["configuracoes"], dependencies=[Depends(get_current_user)])


class IntegrationsUpdate(BaseModel):
    # texto (ou numero) = gravar; None ou "" = remover do arquivo; chave ausente = nao mexer
    values: dict[str, str | StrictInt | StrictFloat | None]


@router.get("/integrations")
def get_integrations() -> dict:
    """Grupos e campos do formulario com o estado atual. Campos secretos vem com `value: null`."""
    return settings_store.describe()


@router.put("/integrations")
def put_integrations(body: IntegrationsUpdate) -> dict:
    """Grava as chaves informadas, recarrega as configuracoes e devolve o mesmo formato do GET."""
    try:
        return settings_store.apply(body.values)
    except settings_store.StoreError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
