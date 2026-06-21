import asyncio
import os
import json
import subprocess
import time
import re
import logging
import psutil
from typing import Dict, Any
from fastapi import FastAPI, WebSocket, Request, WebSocketDisconnect
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse
import uvicorn

# ==========================================
# 1. 核心配置区
# ==========================================
HOST = "0.0.0.0"
PORT = 9999

# 手工端口映射表（完美替代外部 port_map.json）
# 如果正则和 psutil 都抓不到，会来这里兜底
PORT_MAP = {
    "Legacy-Backend": 9001,
    "Legacy-Web": 9002,
    "HMOCR": 8007,
    "AGV-Service": 8080,
    "FRP-Client": 7000
}

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("LogMonitor")

app = FastAPI(title="Log Aggregator")
templates = Jinja2Templates(directory="templates")

# ==========================================
# 2. 核心功能：抓取 PM2 数据并智能提取端口
# ==========================================
def get_port_from_process(pid: int, name: str, args_str: str) -> str:
    """三层端口回退提取逻辑"""
    # 1. 正则解析参数 (适用于 uvicorn / streamlit)
    port_match = re.search(r"(?:--port|--server\.port)\s*=?\s*(\d+)", args_str)
    if port_match:
        return port_match.group(1)
        
    # 2. 查阅手动映射表
    if name in PORT_MAP:
        return str(PORT_MAP[name])
        
    # 3. 使用 psutil 反查网络连接 (适用于 python main.py 这种无参数启动)
    if pid:
        try:
            process = psutil.Process(pid)
            # 获取该进程所有处于 LISTEN 状态的 TCP 端口
            for conn in process.connections(kind='inet'):
                if conn.status == 'LISTEN':
                    return str(conn.laddr.port)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
            
    return "-"

async def get_pm2_data() -> Dict[str, Any]:
    try:
        loop = asyncio.get_running_loop()
        output = await loop.run_in_executor(None, lambda: subprocess.check_output("pm2 jlist", shell=True))
        processes = json.loads(output)
        
        stats_list = []
        flat_logs = {}     # 用于 WebSocket 路径查找 {"OZJ (OUT)": "C:/..."}
        menu_tree = {}     # 用于前端渲染折叠菜单 {"OZJ": {"OUT": "OZJ (OUT)", "ERR": "..."}}

        now = time.time() * 1000

        # 系统日志处理
        pm2_log = os.path.expanduser("~/.pm2/pm2.log")
        if os.path.exists(pm2_log):
            flat_logs["PM2 System Log"] = pm2_log
            menu_tree["PM2 System"] = {"Log": "PM2 System Log"}

        for proc in processes:
            name = proc.get("name")
            pid = proc.get("pid")
            pm2_env = proc.get("pm2_env", {})
            
            # 提取端口
            args = pm2_env.get("args", [])
            args_str = " ".join(args) if isinstance(args, list) else str(args)
            port = get_port_from_process(pid, name, args_str)

            # 整理日志路径，构建层级树 (解决 23 个项目菜单撑爆的问题)
            out_log = pm2_env.get("pm_out_log_path")
            err_log = pm2_env.get("pm_err_log_path")
            
            if name not in menu_tree:
                menu_tree[name] = {}

            if out_log and os.path.exists(out_log):
                key = f"{name} (OUT)"
                flat_logs[key] = out_log
                menu_tree[name]["OUT"] = key
            if err_log and os.path.exists(err_log):
                key = f"{name} (ERR)"
                flat_logs[key] = err_log
                menu_tree[name]["ERR"] = key

            # 状态数据
            uptime_ms = now - pm2_env.get("pm_uptime", now)
            stats_list.append({
                "id": proc.get("pm_id"),
                "name": name,
                "status": pm2_env.get("status"),
                "pid": pid,
                "uptime": int(uptime_ms / 1000),
                "restart": pm2_env.get("restart_time", 0),
                "cpu": f"{proc.get('monit', {}).get('cpu', 0)}%",
                "mem": f"{proc.get('monit', {}).get('memory', 0) / 1024 / 1024:.1f} MB",
                "port": port
            })

        # 清理没有日志的空项目分支
        menu_tree = {k: v for k, v in menu_tree.items() if v}

        return {"stats": stats_list, "flat_logs": flat_logs, "menu_tree": menu_tree}

    except Exception as e:
        logger.error(f"获取 PM2 数据失败: {e}")
        return {"stats": [], "flat_logs": {}, "menu_tree": {}}

# ==========================================
# 3. 路由注册
# ==========================================
@app.get("/", response_class=HTMLResponse)
async def get_dashboard(request: Request):
    data = await get_pm2_data()
    return templates.TemplateResponse("dashboard.html", {
        "request": request, 
        "menu_tree": data["menu_tree"]
    })

@app.get("/api/status")
async def api_status():
    data = await get_pm2_data()
    return data["stats"]

async def file_reader(file_path: str, websocket: WebSocket):
    if not os.path.exists(file_path):
        await websocket.send_text(f"🔴 系统提示：找不到文件 -> {file_path}")
        return
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            f.seek(0, 2)
            f.seek(max(f.tell() - 10000, 0))
            if content := f.read():
                await websocket.send_text(content)
            while True:
                if line := f.readline():
                    await websocket.send_text(line)
                else:
                    curr, end = f.tell(), f.seek(0, 2)
                    if end < curr:
                        f.seek(0, 0)
                        await websocket.send_text("\n--- 日志轮转 ---\n")
                    else:
                        f.seek(curr)
                        await asyncio.sleep(0.1)
    except WebSocketDisconnect: pass

@app.websocket("/ws/{source_name}")
async def websocket_endpoint(websocket: WebSocket, source_name: str):
    await websocket.accept()
    data = await get_pm2_data()
    if file_path := data["flat_logs"].get(source_name):
        await file_reader(file_path, websocket)
    else:
        await websocket.send_text(f"🔴 错误：找不到日志源 {source_name}")
        await websocket.close()

if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)