@echo off
chcp 65001 >nul
cd /d %~dp0
echo ============================================
echo   错题整理与导出工具 - 一键启动
echo ============================================

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] 创建虚拟环境...
    python -m venv .venv
)

echo [2/4] 安装依赖...
".venv\Scripts\python.exe" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple

echo [3/4] 初始化数据库与演示数据...
".venv\Scripts\python.exe" manage.py migrate
".venv\Scripts\python.exe" manage.py seed_demo

echo [4/4] 启动服务：http://127.0.0.1:8000
".venv\Scripts\python.exe" manage.py runserver 127.0.0.1:8000
