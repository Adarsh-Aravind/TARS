; TARS installer hooks (included by electron-builder's NSIS script).
;
; Layout of an install:
;   $INSTDIR\TARS.exe, resources\, ...   the app; replaced on every update
;   $INSTDIR\data\                        TARS's code, Python, Ollama, models and
;                                         the user's settings and memory; kept

; After the app's files are in place: download and set up everything else in
; TARS's setup window (in front, with progress bars). If it doesn't finish,
; TARS.exe carries on with it at the next start.
!macro customInstall
  DetailPrint "Setting up TARS: downloading its AI models (about 11 GB)..."
  ExecWait '"$INSTDIR\${APP_EXECUTABLE_FILENAME}" --setup' $R1
  StrCmp $R1 "0" +2 0
    MessageBox MB_ICONINFORMATION|MB_OK "TARS's setup didn't finish. It will carry on from where it stopped the next time you start TARS." /SD IDOK
!macroend

; Replaces electron-builder's "delete everything in $INSTDIR": the app's files
; go, the data folder stays on an update and is the user's call on uninstall.
!macro customRemoveFiles
  Push $0
  Push $1
  ${ifNot} ${isUpdated}
    MessageBox MB_YESNO|MB_ICONQUESTION "Also delete TARS's AI models and your data (memory, reminders, settings)?$\r$\n$\r$\nYes frees about 14 GB. No keeps them for a later reinstall." /SD IDNO IDNO tars_keep_data
      RMDir /r "$INSTDIR\data"
    tars_keep_data:
  ${endIf}
  FindFirst $0 $1 "$INSTDIR\*.*"
  tars_loop:
    StrCmp $1 "" tars_done
    StrCmp $1 "." tars_next
    StrCmp $1 ".." tars_next
    StrCmp $1 "data" tars_next
    IfFileExists "$INSTDIR\$1\*.*" 0 tars_file
      RMDir /r "$INSTDIR\$1"
      Goto tars_next
    tars_file:
      Delete "$INSTDIR\$1"
    tars_next:
    FindNext $0 $1
    Goto tars_loop
  tars_done:
  FindClose $0
  RMDir "$INSTDIR" ; only removed if nothing is left
  Pop $1
  Pop $0
!macroend
