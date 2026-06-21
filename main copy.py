import asyncio
import os
import json
import subprocess
import time
import re
import logging
from typing import Dict, List, Any
from fastapi import FastAPI, WebSocket, Request, WebSocketDisconnect
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse
import uvicorn

# === 配置日志 ===
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("LogMonitor")

app = FastAPI(title="Log Aggregator")
templates = Jinja2Templates(directory="templates")

# === 配置区域 ===
HOST = "0.0.0.0"
PORT = 9999

# 手动配置的额外日志源（路径相对于本文件或绝对路径）
CUSTOM_LOGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "custom_logs.json")

def _load_custom_logs() -> dict:
    """加载手动配置的日志源（用于 PM2 之外的服务）"""
    if not os.path.exists(CUSTOM_LOGS_FILE):
        return {}
    try:
        with open(CUSTOM_LOGS_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)
            custom = config.get("custom_logs", {})
            # 只保留文件确实存在的条目
            return {k: v for k, v in custom.items() if os.path.exists(v)}
    except Exception as e:
        logger.warning(f"加载自定义日志配置失败: {e}")
        return {}

# === 核心逻辑：获取 PM2 详细信息 (端口 + 日志 + 状态) ===
async def get_pm2_data() -> Dict[str, Any]:
    """
    运行 pm2 jlist 获取所有进程的完整信息。
    返回: {
        "stats": [...用于前端表格...],
        "logs":  { "name": "path", ...用于侧边栏... }
    }
    """
    try:
        # 使用 asyncio 运行 subprocess，防止卡死主线程
        loop = asyncio.get_running_loop()
        # 注意: Windows 下必须 shell=True
        output = await loop.run_in_executor(None, lambda: subprocess.check_output("pm2 jlist", shell=True))
        processes = json.loads(output)
        
        stats_list = []
        logs_dict = {}

        now = time.time() * 1000 # 毫秒

        # 添加 PM2 自身的日志 (如果存在)
        pm2_log_path = os.path.expanduser("~/.pm2/pm2.log")
        if os.path.exists(pm2_log_path):
            logs_dict["PM2 System Log"] = pm2_log_path

        for proc in processes:
            pm2_env = proc.get("pm2_env", {})
            name = proc.get("name")
            
            # --- 1. 智能提取端口 ---
            # PM2 的 args 可能是数组，也可能是字符串
            args = pm2_env.get("args", [])
            args_str = " ".join(args) if isinstance(args, list) else str(args)
            
            # 兼容 uvicorn (--port) 和 streamlit (--server.port)
            # 正则解释：匹配 --port 或 --server.port，后面允许有 = 号，然后捕获数字
            port_match = re.search(r"(?:--port|--server\.port)\s*=?\s*(\d+)", args_str)
            port = port_match.group(1) if port_match else "-"

            # --- 2. 自动获取日志路径 ---
            # 直接从 PM2 获取真实路径，即使 ecosystem.js 里没写，这里也能拿到默认路径
            out_log = pm2_env.get("pm_out_log_path")
            err_log = pm2_env.get("pm_err_log_path")

            if out_log and os.path.exists(out_log):
                logs_dict[f"{name} (OUT)"] = out_log
            if err_log and os.path.exists(err_log):
                logs_dict[f"{name} (ERR)"] = err_log

            # --- 3. 组装状态数据 ---
            # 计算 uptime
            uptime_ms = now - pm2_env.get("pm_uptime", now)
            uptime_s = int(uptime_ms / 1000)
            
            # 内存格式化
            mem_bytes = proc.get("monit", {}).get("memory", 0)
            mem_mb = f"{mem_bytes / 1024 / 1024:.1f} MB"

            stats_list.append({
                "id": proc.get("pm_id"),
                "name": name,
                "status": pm2_env.get("status"),
                "pid": proc.get("pid"),
                "uptime": uptime_s, # 前端负责格式化秒数
                "restart": pm2_env.get("restart_time", 0),
                "cpu": f"{proc.get('monit', {}).get('cpu', 0)}%",
                "mem": mem_mb,
                "port": port  # 修复后的端口
            })

        # 合并手动配置的额外日志源
        logs_dict.update(_load_custom_logs())
        return {"stats": stats_list, "logs": logs_dict}

    except Exception as e:
        logger.error(f"获取 PM2 数据失败: {e}")
        # PM2 失败时，至少返回手动配置的日志源
        return {"stats": [], "logs": _load_custom_logs()}


# === 路由部分 ===

@app.get("/", response_class=HTMLResponse)
async def get_dashboard(request: Request):
    # 页面加载时获取一次最新的日志列表
    data = await get_pm2_data()
    return templates.TemplateResponse("dashboard.html", {
        "request": request, 
        "log_sources": data["logs"] # 将自动发现的日志传给前端生成菜单
    })

@app.get("/api/status")
async def api_status():
    """前端轮询接口"""
    data = await get_pm2_data()
    return data["stats"] # 只返回表格需要的状态数据

# === WebSocket 日志流 ===
async def file_reader(file_path: str, websocket: WebSocket):
    if not os.path.exists(file_path):
        await websocket.send_text(f"🔴 系统提示：找不到日志文件 -> {file_path}")
        return

    try:
        # errors="replace" 防止 GBK/UTF-8 编码报错
        # encoding="utf-8" 是默认假设，如果还是乱码，可以尝试改成 "gb18030"
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            # 首次读取：只读最后 10KB
            f.seek(0, 2)
            file_size = f.tell()
            f.seek(max(file_size - 10000, 0))
            
            content = f.read()
            if content:
                await websocket.send_text(content)

            # 持续监听 (Tail -f 模式)
            while True:
                line = f.readline()
                if line:
                    await websocket.send_text(line)
                else:
                    # 检查文件是否被截断（比如日志轮转了）
                    current_pos = f.tell()
                    f.seek(0, 2)
                    end_pos = f.tell()
                    
                    if end_pos < current_pos:
                        # 文件变小了，说明被重置，从头读
                        f.seek(0, 0)
                        await websocket.send_text("\n--- 日志文件已轮转 ---\n")
                    else:
                        # 没新内容，回到原位休息
                        f.seek(current_pos)
                        await asyncio.sleep(0.1)

    except WebSocketDisconnect:
        logger.info(f"客户端断开: {file_path}")
    except Exception as e:
        logger.error(f"读取异常: {e}")

@app.websocket("/ws/{source_name}")
async def websocket_endpoint(websocket: WebSocket, source_name: str):
    await websocket.accept()
    
    # 每次连接时都重新获取一次路径，确保准确
    data = await get_pm2_data()
    logs_map = data["logs"]
    
    file_path = logs_map.get(source_name)
    
    if not file_path:
        await websocket.send_text(f"🔴 错误：找不到名为 {source_name} 的日志源")
        await websocket.close()
        return

    await file_reader(file_path, websocket)

if __name__ == "__main__":
    # 使用 uvicorn 启动
    uvicorn.run(app, host=HOST, port=PORT)