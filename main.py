import asyncio
import os
import json
import subprocess
import time
import re
from fastapi import FastAPI, WebSocket, Request, WebSocketDisconnect
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse
import uvicorn
import logging

# 配置日志
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("LogMonitor")

app = FastAPI(title="Log Aggregator")
templates = Jinja2Templates(directory="templates")

# === 配置区域 ===
HOST = "0.0.0.0"
PORT = 9999
PM2_CONFIG_PATH = r"C:\nssmp\ecosystem.config.js"

# === 自动发现逻辑 ===
def discover_logs_from_pm2_config():
    """
    解析 ecosystem.config.js 文件，自动生成日志监控列表
    """
    logs = {}
    
    # 1. 添加默认的 PM2 系统日志
    pm2_log = os.path.expanduser(r"~/.pm2/pm2.log")
    if os.path.exists(pm2_log):
        logs["PM2 System Log"] = pm2_log

    if not os.path.exists(PM2_CONFIG_PATH):
        logger.warning(f"⚠️ 配置文件未找到: {PM2_CONFIG_PATH}")
        return logs

    try:
        with open(PM2_CONFIG_PATH, 'r', encoding='utf-8') as f:
            content = f.read()

        # 简单的 JS 解析逻辑 (假设格式比较标准)
        # 我们通过 split('name:') 来粗略分割每个 app 的配置块
        # 这种方法比正则表达式全匹配更健壮一些
        apps_raw = content.split('name:')
        
        for chunk in apps_raw[1:]: # 跳过第一个分割前的部分
            # 1. 提取 Name
            name_match = re.search(r'^\s*["\'](.+?)["\']', chunk)
            if not name_match: continue
            app_name = name_match.group(1)

            # 2. 提取 out_file (正常日志)
            out_match = re.search(r'out_file:\s*["\'](.+?)["\']', chunk)
            if out_match:
                path = out_match.group(1).replace('\\\\', '\\') # 处理 JS 转义
                logs[f"{app_name} (OUT)"] = path

            # 3. 提取 error_file (错误日志)
            err_match = re.search(r'error_file:\s*["\'](.+?)["\']', chunk)
            if err_match:
                path = err_match.group(1).replace('\\\\', '\\')
                logs[f"{app_name} (ERR)"] = path
                
    except Exception as e:
        logger.error(f"❌ 解析配置文件失败: {e}")

    logger.info(f"✅ 已自动发现 {len(logs)} 个日志源")
    return logs

# 初始化日志列表 (启动时执行一次)
LOG_SOURCES = discover_logs_from_pm2_config()


def get_pm2_stats():
    """
    执行 pm2 jlist 命令获取 JSON 格式的进程状态，并尝试从启动参数中提取端口号
    """
    try:
        # shell=True 在 Windows 上是必须的
        result = subprocess.check_output("pm2 jlist", shell=True)
        data = json.loads(result)
        
        stats = []
        now = time.time() * 1000 # 毫秒
        
        for proc in data:
            # 计算运行时间
            pm2_env = proc.get("pm2_env", {})
            uptime_ms = now - pm2_env.get("pm_uptime", now)
            uptime_s = int(uptime_ms / 1000)
            
            # 格式化内存 (Bytes -> MB)
            mem_bytes = proc.get("monit", {}).get("memory", 0)
            mem_mb = f"{mem_bytes / 1024 / 1024:.1f} MB"

            # === 核心：从 args 中提取端口 ===
            # PM2 的 args 可能是列表也可能是字符串
            args = pm2_env.get("args", [])
            args_str = " ".join(args) if isinstance(args, list) else str(args)
            
            # 正则匹配 --port 1234 或 --port=1234
            # 这里的正则兼容了 uvicorn 的常见写法
            port_match = re.search(r"--port\s*=?\s*(\d+)", args_str)
            port = port_match.group(1) if port_match else "-"
            # ===============================
            
            stats.append({
                "id": proc.get("pm_id"),
                "name": proc.get("name"),
                "namespace": pm2_env.get("namespace", "default"),
                "mode": pm2_env.get("exec_mode", "fork"),
                "pid": proc.get("pid"),
                "uptime": f"{uptime_s}s",
                "restart": pm2_env.get("restart_time", 0),
                "status": pm2_env.get("status"),
                "cpu": f"{proc.get('monit', {}).get('cpu', 0)}%",
                "mem": mem_mb,
                "user": pm2_env.get("username", "N/A"),
                "port": port  # 新增端口字段
            })
        return stats
    except Exception as e:
        logger.error(f"PM2 Fetch Error: {e}")
        return []

@app.get("/", response_class=HTMLResponse)
async def get_dashboard(request: Request):
    # 每次刷新页面都重新加载一次配置，这样不用重启服务也能看到新加的项目
    global LOG_SOURCES
    LOG_SOURCES = discover_logs_from_pm2_config()
    
    return templates.TemplateResponse("dashboard.html", {
        "request": request, 
        "log_sources": LOG_SOURCES
    })

@app.get("/api/status")
async def api_status():
    """前端轮询这个接口获取最新 PM2 状态"""
    return get_pm2_stats()

async def file_reader(file_path: str, websocket: WebSocket):
    if not os.path.exists(file_path):
        await websocket.send_text(f"🔴 系统提示：找不到文件 -> {file_path}")
        return

    try:
        # errors="replace" 防止 Windows GBK/UTF-8 编码报错
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            # 首次读取：只读最后 5000 字节，避免卡顿
            f.seek(0, 2)
            file_size = f.tell()
            f.seek(max(file_size - 5000, 0))
            
            # 发送历史数据
            content = f.read()
            if content:
                await websocket.send_text(content)

            # 持续监听新增内容 (tail -f)
            while True:
                line = f.readline()
                if line:
                    await websocket.send_text(line)
                else:
                    await asyncio.sleep(0.1) # 没数据时休息

    except WebSocketDisconnect:
        # 捕获断开连接异常，直接记录日志并退出，不要再 send_text
        logger.info(f"客户端断开连接: {file_path}")
        return 
        
    except Exception as e:
        # 对于其他真正的错误，尝试发送提示，但也要防止发送失败
        logger.error(f"读取文件出错: {e}")
        try:
            await websocket.send_text(f"🔴 读取错误：{str(e)}")
        except:
            # 如果连报错都发不出去（比如连接已死），就直接忽略
            pass

@app.websocket("/ws/{source_name}")
async def websocket_endpoint(websocket: WebSocket, source_name: str):
    await websocket.accept()
    
    # 再次确保列表是最新的
    current_logs = discover_logs_from_pm2_config()
    file_path = current_logs.get(source_name)
    
    if not file_path:
        await websocket.send_text(f"🔴 错误：找不到日志源 {source_name}")
        await websocket.close()
        return

    try:
        await file_reader(file_path, websocket)
    except WebSocketDisconnect:
        logger.info(f"WebSocket 连接断开: {source_name}")
    except Exception as e:
        logger.error(f"WebSocket 未知错误: {e}")
        # 这里不需要再 close 了，因为异常冒泡通常意味着连接已经不稳定
if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)