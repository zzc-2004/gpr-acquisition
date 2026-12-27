Unicode true
RequestExecutionLevel user
ManifestDPIAware true
!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "x64.nsh"
!include "WordFunc.nsh"
!include "${INDEX}"
!define PRODUCT "GPR采集助手"
!define APP "${PRODUCT}.exe"
!define ID "GPRAcquisition"
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\GPRAcquisition"
!define MARK ".gpr-product.ini"
!define UNEXE "GPR-Uninstall.exe"
!define MUI_ICON "${PAYLOAD}\_internal\gpr_icon.ico"
!define MUI_UNICON "${PAYLOAD}\_internal\gpr_icon.ico"
!define MUI_ABORTWARNING
Name "${PRODUCT} ${APPVER}"
OutFile "${PACKAGE}"
InstallDir "$LOCALAPPDATA\Programs\${ID}"
SetCompressor /SOLID lzma
VIProductVersion "${APPVER}.0"
VIAddVersionKey /LANG=2052 "ProductName" "${PRODUCT}"
VIAddVersionKey /LANG=2052 "ProductVersion" "${APPVER}"
VIAddVersionKey /LANG=2052 "FileVersion" "${APPVER}"
VIAddVersionKey /LANG=2052 "LegalCopyright" "GPR Acquisition"
VIAddVersionKey /LANG=2052 "FileDescription" "${PRODUCT} Windows x64 安装程序"
ShowInstDetails nevershow
ShowUninstDetails nevershow
!define MUI_WELCOMEPAGE_TITLE "安装 ${PRODUCT} ${APPVER}"
!define MUI_WELCOMEPAGE_TEXT "本程序将安装到当前用户的目录。$\r$\n$\r$\n$INSTDIR$\r$\n$\r$\n请先结束采集并关闭软件。升级保留材料、标定、设置和采集数据。$\r$\n$\r$\n安装包不含厂商驱动。离线分析无需连接设备。"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP}"
!define MUI_FINISHPAGE_RUN_NOTCHECKED
!define MUI_FINISHPAGE_RUN_TEXT "打开 ${PRODUCT}"
!insertmacro MUI_PAGE_FINISH
!define MUI_UNCONFIRMPAGE_TEXT_TOP "将移除程序和快捷方式。保留用户的设置、材料、驱动和采集数据。请先结束采集并关闭程序。"
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
Var TestID
Var Stage
Var Failed
Var StoredDesktop
Var MenuLink
Var DesktopLink
Var Visited
Var Started
Var Lock

!macro Fatal Code Message
  SetErrorLevel ${Code}
  MessageBox MB_ICONSTOP|MB_OK "${Message}" /SD IDOK
  Quit
!macroend
!macro Common Prefix
Function ${Prefix}VerifyDir
  Pop $0
  System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR\$0")i.r1'
  IntCmp $1 -1 done
  IntOp $2 $1 & 0x410
  IntCmp $2 16 done
  !insertmacro Fatal 13 "目标路径中存在链接或同名文件。请检查 $INSTDIR\$0"
done:
FunctionEnd
Function ${Prefix}VerifyFile
  Pop $0
  System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR\$0")i.r1'
  IntCmp $1 -1 done
  IntOp $2 $1 & 0x410
  IntCmp $2 0 done
  !insertmacro Fatal 13 "文件位置存在链接或同名文件夹。请检查 $INSTDIR\$0"
done:
FunctionEnd
Function ${Prefix}Init
  SetShellVarContext current
  ${IfNot} ${RunningX64}
    !insertmacro Fatal 10 "需要 64 位 Windows。"
  ${EndIf}
  SetRegView 64
  StrCpy $TestID ""
  ${${Prefix}GetParameters} $0
  ClearErrors
  ${${Prefix}GetOptions} $0 "/TESTID=" $TestID
  IfErrors regular
  ; A test identifier is never interpreted as a user-selected directory.
  StrLen $1 $TestID
  StrCmp $1 32 +2
    Goto badid
  StrCpy $1 0
idloop:
  StrCpy $2 $TestID 1 $1
  StrCmp $2 "" testpath
  StrCpy $3 "0123456789abcdef"
  StrCpy $4 0
hexloop:
  StrCpy $5 $3 1 $4
  StrCmp $5 "" badid
  StrCmp $5 $2 nextdigit
  IntOp $4 $4 + 1
  Goto hexloop
nextdigit:
  IntOp $1 $1 + 1
  Goto idloop
badid:
  !insertmacro Fatal 11 "隔离测试编号无效。"
testpath:
  StrCpy $6 "$TEMP\GPR-Test-$TestID"
  StrCpy $MenuLink "$6\StartMenu.lnk"
  StrCpy $DesktopLink "$6\Desktop.lnk"
  Goto selected
regular:
  StrCpy $TestID ""
  StrCpy $6 "$LOCALAPPDATA\Programs\${ID}"
  StrCpy $MenuLink "$SMPROGRAMS\${PRODUCT}.lnk"
  StrCpy $DesktopLink "$DESKTOP\${PRODUCT}.lnk"
selected:
  !if "${Prefix}" == "un."
    ${If} $6 != $INSTDIR
      !insertmacro Fatal 14 "卸载程序不在登记目录内。"
    ${EndIf}
  !endif
  ReadEnvStr $7 "GPR_SETUP_TEST_ID"
  ${If} $7 != $TestID
    !insertmacro Fatal 24 "隔离测试环境与编号不匹配。"
  ${EndIf}
  StrCpy $INSTDIR $6
  System::Call 'kernel32::CreateMutexW(p 0,i 0,w "Local\GPRAcquisitionSetup-$TestID")p.r0 ?e'
  Pop $1
  StrCpy $Lock $0
  ${If} $0 == 0
  ${OrIf} $1 == 183
    !insertmacro Fatal 12 "已有一个安装或卸载任务。"
  ${EndIf}
  Push "."
  Call ${Prefix}VerifyDir
  !insertmacro ForDirs ${Prefix}VerifyDir
  !insertmacro ForFiles ${Prefix}VerifyFile
FunctionEnd
!macroend
!insertmacro Common ""
!insertmacro Common "un."

Function EnsureFree
  Pop $0
  IfFileExists "$INSTDIR\$0" 0 done
    !insertmacro Fatal 16 "目标路径已有文件 $0，已停止以免覆盖。"
done:
FunctionEnd
Function .onInit
  Call Init
  ${If} $TestID != ""
    SectionSetFlags 1 ${SF_SELECTED}
  ${EndIf}
  StrCpy $Started 0
  StrCpy $StoredDesktop 0
  IfFileExists "$INSTDIR\${MARK}" upgrade
  !insertmacro ForFiles EnsureFree
  IfFileExists "$MenuLink" conflict
  Return
upgrade:
  ReadINIStr $0 "$INSTDIR\${MARK}" "Install" "Name"
  StrCmp $0 "${ID}" 0 conflict
  ReadINIStr $0 "$INSTDIR\${MARK}" "Install" "TestID"
  StrCmp $0 $TestID 0 conflict
  ReadINIStr $0 "$INSTDIR\${MARK}" "Install" "Version"
  ${VersionCompare} "$0" "${APPVER}" $1
  ${If} $1 == 1
    !insertmacro Fatal 15 "当前已安装更新版本 $0。"
  ${EndIf}
  ReadINIStr $StoredDesktop "$INSTDIR\${MARK}" "Install" "Desktop"
  ${If} $StoredDesktop == 1
    SectionSetFlags 1 ${SF_SELECTED}
  ${EndIf}
  Return
conflict:
  !insertmacro Fatal 16 "目标路径已有其他程序或同名快捷方式，已停止以免覆盖。"
FunctionEnd

Function MakeFolders
  Pop $0
  CreateDirectory "$Stage\old\$0"
  CreateDirectory "$INSTDIR\$0"
FunctionEnd
Function Swap
  Pop $0
  IfFileExists "$Stage\new\$0" 0 fault
  IntOp $Visited $Visited + 1
  IfFileExists "$INSTDIR\$0" 0 write
  ClearErrors
  Rename "$INSTDIR\$0" "$Stage\old\$0"
  IfErrors fault
write:
  ClearErrors
  Rename "$Stage\new\$0" "$INSTDIR\$0"
  IfErrors fault
  Return
fault:
  StrCpy $Failed "$0"
  StrCpy $Started 2
  Call Rollback
  !insertmacro Fatal 17 "无法替换 $Failed。已尝试还原文件。请关闭程序并检查权限和磁盘空间。"
FunctionEnd
Function Restore
  Pop $0
  IntCmp $Visited 0 done done
  IntOp $Visited $Visited - 1
  IfFileExists "$Stage\new\$0" restore
  Delete "$INSTDIR\$0"
restore:
  IfFileExists "$Stage\old\$0" 0 done
  Rename "$Stage\old\$0" "$INSTDIR\$0"
done:
FunctionEnd
Function RemoveStaged
  Pop $0
  Delete "$Stage\new\$0"
  StrCmp $Started 2 +2
    Delete "$Stage\old\$0"
FunctionEnd
Function RemoveFolders
  Pop $0
  RMDir "$Stage\new\$0"
  RMDir "$Stage\old\$0"
FunctionEnd
Function Cleanup
  SetOutPath "$TEMP"
  !insertmacro ForFiles RemoveStaged
  !insertmacro ForDirs RemoveFolders
  RMDir "$Stage\old"
  RMDir "$Stage\new"
  RMDir "$Stage"
FunctionEnd
Function Rollback
  !insertmacro ForFiles Restore
  ; The exe was moved first so no new process can load half-updated files.
  IfFileExists "$Stage\old\${APP}" 0 +2
    Rename "$Stage\old\${APP}" "$INSTDIR\${APP}"
  Call Cleanup
FunctionEnd
Function .onInstFailed
  StrCmp $Started 1 0 done
  Call Cleanup
done:
FunctionEnd

Section "程序与开始菜单快捷方式" SEC_CORE
  SectionIn RO
  ClearErrors
  CreateDirectory "$INSTDIR"
  IfErrors stagefault
  ClearErrors
  GetTempFileName $Stage "$INSTDIR"
  IfErrors stagefault
  Delete "$Stage"
  CreateDirectory "$Stage"
  CreateDirectory "$Stage\new"
  CreateDirectory "$Stage\old"
  IfErrors stagefault
  StrCpy $Started 1
  ClearErrors
  !insertmacro ForDirs MakeFolders
  IfErrors stagefault
  SetOutPath "$Stage\new"
  SetOverwrite on
  File "${PAYLOAD}\${APP}"
  SetOutPath "$Stage\new\_internal"
  File /r "${PAYLOAD}\_internal\*"
  SetOutPath "$Stage\new"
  ClearErrors
  WriteUninstaller "$Stage\new\${UNEXE}"
  WriteINIStr "$Stage\new\${MARK}" "Install" "Name" "${ID}"
  WriteINIStr "$Stage\new\${MARK}" "Install" "Version" "${APPVER}"
  WriteINIStr "$Stage\new\${MARK}" "Install" "TestID" "$TestID"
  WriteINIStr "$Stage\new\${MARK}" "Install" "Desktop" "$StoredDesktop"
  IfErrors stagefault
  SetOutPath "$INSTDIR"
  StrCpy $Visited 0
  IfFileExists "$INSTDIR\${APP}" 0 applyFiles
  ClearErrors
  Rename "$INSTDIR\${APP}" "$Stage\old\${APP}"
  IfErrors 0 applyFiles
    StrCpy $Started 2
    Call Cleanup
    !insertmacro Fatal 17 "主程序正在使用，请先关闭软件。"
applyFiles:
  !insertmacro ForFiles Swap
  StrCpy $Started 3
  Call Cleanup
  SetOutPath "$INSTDIR"
  ClearErrors
  CreateShortCut "$MenuLink" "$INSTDIR\${APP}"
  ${If} $TestID == ""
    WriteRegStr HKCU "${KEY}" "DisplayName" "${PRODUCT}"
    WriteRegStr HKCU "${KEY}" "DisplayVersion" "${APPVER}"
    WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\${APP}"
    WriteRegStr HKCU "${KEY}" "Publisher" "GPR Acquisition"
    WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${KEY}" "UninstallString" '$\"$INSTDIR\${UNEXE}$\"'
    WriteRegStr HKCU "${KEY}" "QuietUninstallString" '$\"$INSTDIR\${UNEXE}$\" /S'
    WriteRegDWORD HKCU "${KEY}" "EstimatedSize" ${KIB}
    WriteRegDWORD HKCU "${KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
  ${EndIf}
  IfErrors registration
  Goto done
stagefault:
  StrCmp $Started 1 0 +2
    Call Cleanup
  !insertmacro Fatal 18 "无法准备安装文件，请确认当前用户有写入权限并留足磁盘空间。"
registration:
  !insertmacro Fatal 19 "程序已复制，快捷方式或注册未完成。请检查权限并重新安装。"
done:
SectionEnd

Section /o "桌面快捷方式" SEC_DESKTOP
  ${If} $StoredDesktop != 1
    IfFileExists "$DesktopLink" done
  ${EndIf}
  SetOutPath "$INSTDIR"
  CreateShortCut "$DesktopLink" "$INSTDIR\${APP}"
  WriteINIStr "$INSTDIR\${MARK}" "Install" "Desktop" "1"
done:
SectionEnd
!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_CORE} "安装主程序和运行环境。无需单独安装 Python。"
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_DESKTOP} "为当前用户创建桌面快捷方式。"
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Function un.onInit
  Call un.Init
  ReadINIStr $0 "$INSTDIR\${MARK}" "Install" "Name"
  ReadINIStr $1 "$INSTDIR\${MARK}" "Install" "TestID"
  ReadINIStr $2 "$INSTDIR\${MARK}" "Install" "Version"
  ${If} $0 != "${ID}"
  ${OrIf} $1 != $TestID
  ${OrIf} $2 != "${APPVER}"
    !insertmacro Fatal 20 "安装标记不匹配，已取消卸载。"
  ${EndIf}
  ReadINIStr $StoredDesktop "$INSTDIR\${MARK}" "Install" "Desktop"
FunctionEnd
Function un.RemoveFile
  Pop $0
  StrCmp $0 "${UNEXE}" done
  StrCmp $0 "${MARK}" done
  IfFileExists "$INSTDIR\$0" 0 done
  ClearErrors
  Delete "$INSTDIR\$0"
  IfErrors 0 done
    !insertmacro Fatal 21 "无法移除 $0。请关闭程序后重试。"
done:
FunctionEnd
Function un.RemoveDir
  Pop $0
  RMDir "$INSTDIR\$0"
FunctionEnd
Section "Uninstall"
  SetOutPath "$TEMP"
  Push "${APP}"
  Call un.RemoveFile
  !insertmacro ForFiles un.RemoveFile
  !insertmacro ForDirs un.RemoveDir
  Delete "$MenuLink"
  ${If} $StoredDesktop == 1
    Delete "$DesktopLink"
  ${EndIf}
  ${If} $TestID == ""
    DeleteRegKey HKCU "${KEY}"
  ${EndIf}
  Delete "$INSTDIR\${MARK}"
  Delete "$INSTDIR\${UNEXE}"
  RMDir "$INSTDIR"
SectionEnd
