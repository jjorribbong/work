@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [1/3] 가상환경 만들기
py -3 -m venv .venv || python -m venv .venv
echo [2/3] 라이브러리 설치
.venv\Scripts\python -m pip install -q --upgrade pip
.venv\Scripts\python -m pip install -q -r requirements.txt
echo [3/3] 포털 비밀번호 저장
.venv\Scripts\python setup_credentials.py
echo.
echo 설치 완료. 다음: config.yaml 확인 후  run.bat  으로 시험 실행, 이어서 register_task.ps1 실행
pause
