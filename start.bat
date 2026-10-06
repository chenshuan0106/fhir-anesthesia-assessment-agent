@echo off
chcp 65001 >nul
setlocal
rem 麻醉前評估服務：雙擊即可更新程式、準備虛擬環境並啟動。
rem 以本檔所在資料夾為專案位置，兩台電腦路徑不同也能用。
cd /d "%~dp0"
title 麻醉前評估服務

echo.
echo [1/5] 更新程式碼
where git >nul 2>&1
if errorlevel 1 (
    echo     找不到 git，略過更新，使用目前版本。
) else (
    git pull --ff-only
    if errorlevel 1 echo     無法自動更新，可能有本機修改或網路問題，先用目前版本繼續。
)

echo.
echo [2/5] 檢查虛擬環境
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys" >nul 2>&1
    if errorlevel 1 (
        echo     虛擬環境無法使用，可能是從另一台電腦複製來的，重新建立。
        rmdir /s /q ".venv"
    )
)
if not exist ".venv\Scripts\python.exe" (
    echo     建立虛擬環境...
    python -m venv .venv
    if errorlevel 1 goto :no_python
)
call ".venv\Scripts\activate.bat"

echo.
echo [3/5] 安裝或更新套件
python -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :pip_failed

echo.
echo [4/5] 檢查設定檔
if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo     已建立 .env，預設連到 HAPI 公開測試站。
) else (
    echo     使用現有的 .env
)

echo.
echo [5/5] 啟動服務：http://localhost:8000/
echo     要停止服務，在這個視窗按 Ctrl+C。
start "" cmd /c "timeout /t 3 >nul & start http://localhost:8000/"
python -m uvicorn app:app --port 8000
goto :end

:no_python
echo.
echo 找不到 Python。請安裝 Python 3.11 以上版本，安裝時勾選 Add python.exe to PATH，再重新執行。
goto :end

:pip_failed
echo.
echo 套件安裝失敗，請確認網路連線後再執行一次。

:end
echo.
pause
