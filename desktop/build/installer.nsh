; Clipador: ajustes do instalador NSIS (incluido pelo electron-builder, veja electron-builder.yml).
;
; A instalacao e sempre por usuario, sem pedir administrador (contrato, secao 9). Sem isto o instalador
; assistido mostraria a pagina "so para mim / para todos os usuarios".
!macro customInstallMode
  StrCpy $isForceCurrentInstall "1"
!macroend

; Desinstalar e atualizar (o Setup novo roda o desinstalador antigo) apagam so o que o instalador gravou.
; O padrao do electron-builder e "RMDir /r $INSTDIR", que leva junto qualquer pasta criada dentro da pasta de
; instalacao: a pasta de dados, se o usuario a pos ali, ou data\ e gpu\ quando o programa e instalado em
; %LOCALAPPDATA%\Clipador. Aqui saem resources\, locales\ e os arquivos do Electron na raiz, pelo nome ou
; pela extensao; a pasta de instalacao so e removida se ficar vazia (RMDir sem /r).
; Ao trocar a versao do Electron, confira a raiz de dist\win-unpacked: um arquivo novo com outra extensao
; precisa entrar nesta lista, ou fica para tras na desinstalacao.
!macro customRemoveFiles
  SetOutPath $TEMP ; sai de $INSTDIR para a pasta poder ser removida
  RMDir /r "$INSTDIR\resources"
  RMDir /r "$INSTDIR\locales"
  Delete "$INSTDIR\*.exe"
  Delete "$INSTDIR\*.dll"
  Delete "$INSTDIR\*.pak"
  Delete "$INSTDIR\*.bin"
  Delete "$INSTDIR\*.dat"
  Delete "$INSTDIR\vk_swiftshader_icd.json"
  Delete "$INSTDIR\LICENSE.electron.txt"
  Delete "$INSTDIR\LICENSES.chromium.html"
  Delete "$INSTDIR\uninstallerIcon.ico"
  RMDir "$INSTDIR"
!macroend
