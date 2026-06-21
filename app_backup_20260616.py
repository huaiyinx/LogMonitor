"""
============================================================================
LogMonitor v5.0 —— st.dialog 弹窗日志查看器
============================================================================
  - 侧边栏: selectbox 一键选日志，告别按钮卡顿
  - 日志: @st.dialog(width="large") 弹窗模式，全宽模态框
  - 仪表盘: @st.fragment(run_every=5) 独立自动刷新
  - 零 CSS Hack，全原生 Streamlit 组件
============================================================================
"""

import subprocess
import json
import os
import re
from datetime import datetime
from collections import defaultdict
from typing import Dict, List, Optional

import streamlit as st
import pandas as pd

# ============================================================
st.set_page_config(
    page_title="PM2 服务监控", page_icon="⚡",
    layout="wide", initial_sidebar_state="expanded", menu_items=None,
)

st.markdown("""
<style>
    #MainMenu, header[data-testid="stHeader"], footer {visibility: hidden;}
    button[title="View fullscreen"] {display: none;}
    .block-container {padding: 0.8rem 1.2rem 0.3rem 1.2rem;}
    section[data-testid="stSidebar"] .block-container {padding: 0.8rem 0.6rem;}
</style>
""", unsafe_allow_html=True)

# ============================================================
PM2_CMD = r"C:\Users\admin\AppData\Roaming\npm\pm2.cmd"
CUSTOM_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "custom_logs.json")

PORT_MAP: Dict[str, int] = {
    "ERP-Gateway": 9090, "AGV-Service": 8010, "NavHub": 8009,
    "LobeHub": None, "FRP-Server": 7000, "FRP-Client": None, "FRP-HK": None,
    "zaitu-oadb-sync": None,
}

SERVICE_CATEGORY: Dict[str, str] = defaultdict(lambda: "other")
SERVICE_CATEGORY.update({
    "OZJ": "core", "OZJtest": "core", "zaitu-service": "core",
    "zaitu-test": "core", "zaitu-oadb-sync": "core",
    "LogMonitor": "infra", "ERP-Gateway": "infra",
    "FRP-Server": "infra", "FRP-Client": "infra", "FRP-HK": "infra",
    "HMOCR": "ai", "Legacy-Backend": "ai", "Legacy-Web": "ai",
    "ScanHelper": "tool", "NavHub": "tool", "AGV-Service": "tool",
})

CAT_EMOJI = {"core": "🔵", "ai": "🟣", "infra": "🟢", "tool": "🟠", "other": "⚪", "custom": "🟡"}
STATUS_EMOJI = {"online": "🟢", "errored": "🔴", "stopped": "⏸"}

# ============================================================
# 数据层
# ============================================================

def _parse_named_ports_from_netstat() -> Dict[int, int]:
    mapping: Dict[int, int] = {}
    try:
        out = subprocess.check_output("netstat -ano", shell=True, timeout=5).decode("gbk", errors="replace")
        for line in out.splitlines():
            if "LISTENING" not in line: continue
            parts = line.split()
            if len(parts) < 5: continue
            try: pid = int(parts[-1])
            except ValueError: continue
            m = re.search(r":(\d+)$", parts[1])
            if not m: continue
            port = int(m.group(1))
            if port < 1000 or port in (3389, 5985, 5986): continue
            if pid not in mapping: mapping[pid] = port
    except Exception: pass
    return mapping


def get_port_from_process(name: str, pid: int, args_list: List[str]) -> Optional[int]:
    if args_list:
        args_str = " ".join(args_list) if isinstance(args_list, list) else str(args_list)
        m = re.search(r"(?:--port|--server\.port)\s*=?\s*(\d+)", args_str)
        if m: return int(m.group(1))
    pm = PORT_MAP.get(name)
    if pm is not None: return pm
    if pid and pid > 0:
        net = _parse_named_ports_from_netstat()
        if pid in net: return net[pid]
    return None


def _format_uptime(seconds: int) -> str:
    if seconds < 60: return f"{seconds}s"
    if seconds < 3600: return f"{seconds // 60}m"
    if seconds < 86400: return f"{seconds // 3600}h {(seconds % 3600) // 60}m"
    d = seconds // 86400; h = (seconds % 86400) // 3600
    return f"{d}d {h}h"


def _load_custom_logs() -> Dict[str, str]:
    if not os.path.exists(CUSTOM_LOG): return {}
    try:
        with open(CUSTOM_LOG, "r", encoding="utf-8") as f:
            return {k: v for k, v in json.load(f).get("custom_logs", {}).items() if os.path.exists(v)}
    except Exception: return {}


@st.cache_data(ttl=3)
def fetch_pm2_data() -> Dict:
    stats_list: List[Dict] = []
    logs_dict: Dict[str, str] = {}
    now_ms = __import__("time").time() * 1000

    try:
        output = subprocess.check_output(f'"{PM2_CMD}" jlist', shell=True, timeout=8)
        processes = json.loads(output)
    except Exception as e:
        return {"stats": [], "logs": _load_custom_logs(), "error": str(e)}

    pm2_log = os.path.expanduser("~/.pm2/pm2.log")
    if os.path.exists(pm2_log): logs_dict["PM2 System Log"] = pm2_log

    for proc in processes:
        pm2_env = proc.get("pm2_env", {})
        name = proc.get("name", "unknown")
        pid = proc.get("pid", 0)
        args = pm2_env.get("args", [])
        status = pm2_env.get("status", "unknown")
        port = get_port_from_process(name, pid, args)
        out_log = pm2_env.get("pm_out_log_path", "")
        err_log = pm2_env.get("pm_err_log_path", "")
        if out_log and os.path.exists(out_log): logs_dict[f"{name} (OUT)"] = out_log
        if err_log and os.path.exists(err_log): logs_dict[f"{name} (ERR)"] = err_log
        uptime_s = max(0, int((now_ms - pm2_env.get("pm_uptime", now_ms)) / 1000))
        mem_mb = round(proc.get("monit", {}).get("memory", 0) / 1024 / 1024, 1)
        cpu_pct = proc.get("monit", {}).get("cpu", 0)
        stats_list.append({
            "id": proc.get("pm_id"), "name": name, "status": status,
            "pid": pid, "port": port if port else None, "uptime_s": uptime_s,
            "uptime": _format_uptime(uptime_s), "restart": pm2_env.get("restart_time", 0),
            "cpu": cpu_pct, "mem_mb": mem_mb, "category": SERVICE_CATEGORY.get(name, "other"),
        })
    logs_dict.update(_load_custom_logs())
    return {"stats": stats_list, "logs": logs_dict, "error": None}


def read_tail(file_path: str, tail_bytes: int = 100000) -> str:
    if not os.path.exists(file_path): return ""
    try:
        with open(file_path, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - tail_bytes))
            raw = f.read()
        for enc in ("utf-8", "gbk", "latin-1"):
            try: return raw.decode(enc, errors="replace")
            except Exception: continue
        return raw.decode("latin-1", errors="replace")
    except Exception as e:
        return f"[读取失败] {e}"


# ============================================================
# 构建日志选项
# ============================================================
def build_log_options(data: Dict):
    """返回 (options列表, {label: path} 映射)"""
    logs = data.get("logs", {})
    stats = data.get("stats", [])
    svc_status = {s["name"]: s.get("status", "unknown") for s in stats}
    pm2_svc_names = {s["name"] for s in stats}

    # 按服务分组
    grouped: Dict[str, List] = defaultdict(list)
    cat_map: Dict[str, str] = {}
    for log_name, log_path in sorted(logs.items()):
        base = re.sub(r"\s*\((OUT|ERR)\)$", "", log_name)
        grouped[base].append((log_name, log_path))
        cat_map[base] = SERVICE_CATEGORY.get(base, "custom" if base not in pm2_svc_names else "other")

    # 构建选项
    cat_order = {"core": 0, "ai": 1, "infra": 2, "tool": 3, "other": 4, "custom": 5}
    sorted_svcs = sorted(grouped.items(), key=lambda x: (cat_order.get(cat_map[x[0]], 5), x[0]))

    options = {}
    for svc_name, entries in sorted_svcs:
        status = svc_status.get(svc_name, "custom")
        status_icon = STATUS_EMOJI.get(status, "⚪")
        cat = cat_map.get(svc_name, "other")
        cat_icon = CAT_EMOJI.get(cat, "⚪")
        prefix = f"{status_icon} {cat_icon}"

        if len(entries) == 1:
            ln, lp = entries[0]
            label = f"{prefix} {svc_name}"
            options[label] = (ln, lp)
        else:
            for ln, lp in sorted(entries):
                tag = "⚠ ERR" if "(ERR)" in ln else "📄 OUT"
                label = f"{prefix} {svc_name}  {tag}"
                options[label] = (ln, lp)
    return options


# ============================================================
# 侧边栏
# ============================================================
def render_sidebar(data: Dict):
    with st.sidebar:
        st.markdown("### ⚡ PM2 监控")
        st.caption("Windows Server · 192.168.1.122")

        options = build_log_options(data)
        if not options:
            st.warning("未找到日志源")
            return

        # 当前选中
        current = st.session_state.get("selected_log_key", None)

        # 如果当前选中不在 options 里（比如服务被下线了），重置
        if current and current not in options:
            current = None
            st.session_state.selected_log_key = None
            st.session_state.pending_dialog = None

        # 构造 index
        labels = list(options.keys())
        idx = labels.index(current) if current in labels else None

        st.markdown("#### 📋 日志源")
        selected_label = st.selectbox(
            "选择日志源",
            options=labels,
            index=idx,
            label_visibility="collapsed",
            key="log_selector_v5",
            placeholder="点击选择一个服务...",
        )

        # 同步到 session_state
        if selected_label != current:
            st.session_state.selected_log_key = selected_label
            ln, lp = options[selected_label]
            st.session_state.pending_dialog = {"name": ln, "path": lp}
            st.rerun()

        st.divider()
        st.caption(f"⏱ {datetime.now().strftime('%H:%M:%S')}")


# ============================================================
# 日志弹窗 (st.dialog)
# ============================================================
@st.dialog("📄 日志查看器", width="large")
def log_dialog(log_name: str, log_path: str):
    """全宽模态弹窗 —— 显示日志"""
    st.caption(f"📂 {log_path}")

    # 工具栏
    t1, t2, t3, t4, t5 = st.columns([3, 1, 1, 1, 1])
    with t1:
        search = st.text_input("🔍 关键词过滤", key="dlg_search", label_visibility="collapsed",
                               placeholder="输入关键词...")
    with t2:
        show_ln = st.checkbox("行号", True, key="dlg_ln")
    with t3:
        err_only = st.checkbox("仅错误", False, key="dlg_err")
    with t4:
        reverse = st.checkbox("倒序", True, key="dlg_rev")
    with t5:
        tail_bytes = st.selectbox("读取量",
            [10000, 50000, 100000, 200000, 500000],
            index=2, format_func=lambda x: f"{x//1000}KB",
            key="dlg_tail", label_visibility="collapsed")

    # 读取 & 过滤
    content = read_tail(log_path, tail_bytes=tail_bytes)
    lines = content.splitlines()

    if err_only:
        lines = [l for l in lines if re.search(
            r"\b(ERROR|CRITICAL|FATAL|Traceback|Exception|Error)\b", l, re.I)]
        if not lines:
            lines = ["[没有匹配的 ERROR 行]"]

    if search:
        lines = [l for l in lines if search.lower() in l.lower()]

    if reverse:
        lines = list(reversed(lines))

    total = len(lines)
    if total > 1000:
        lines = lines[:1000] if reverse else lines[-1000:]
        st.caption(f"显示 {'最新' if reverse else '最后'} 1000 行 / 共 {total} 行")

    # 渲染
    st.code("\n".join(lines), language=None, line_numbers=show_ln)

    c1, c2 = st.columns([1, 5])
    with c1:
        if st.button("🔄 刷新", key="dlg_refresh", use_container_width=True):
            st.rerun()
    with c2:
        st.caption(f"共 {len(lines)} 行")


# ============================================================
# 仪表盘 (fragment 自动刷新)
# ============================================================
@st.fragment(run_every=5)
def render_dashboard():
    data = fetch_pm2_data()
    if data.get("error"):
        st.error(f"⚠️ PM2: {data['error']}")
        return

    stats = data.get("stats", [])

    st.markdown("#### 🖥️ 服务监控中心")
    st.caption(f"PM2 · 刷新 {datetime.now().strftime('%H:%M:%S')}")

    total = len(stats)
    online = sum(1 for s in stats if s["status"] == "online")
    errored = sum(1 for s in stats if s["status"] == "errored")
    stopped = sum(1 for s in stats if s["status"] == "stopped")

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("🟢 在线", online, f"/ {total}")
    c2.metric("🔴 异常", errored, delta_color="inverse")
    c3.metric("⏸ 停止", stopped)
    c4.metric("🔄 重启", sum(s["restart"] for s in stats))

    if stats:
        df = pd.DataFrame(stats)
        cols = ["id", "name", "status", "pid", "port", "uptime", "restart", "cpu", "mem_mb", "category"]
        df = df[[c for c in cols if c in df.columns]]
        df.columns = ["ID","服务","状态","PID","端口","运行","重启","CPU%","MB","分类"]
        df["端口"] = df["端口"].apply(lambda x: int(x) if pd.notna(x) and x else "")
        st.dataframe(
            df, hide_index=True, use_container_width=True,
            height=min(35 * len(stats) + 38, 520),
            column_config={
                "ID": st.column_config.NumberColumn(width="small"),
                "服务": st.column_config.TextColumn(width="medium"),
                "状态": st.column_config.TextColumn(width="small"),
                "PID": st.column_config.NumberColumn(width="small"),
                "端口": st.column_config.NumberColumn(width="small"),
                "运行": st.column_config.TextColumn(width="small"),
                "重启": st.column_config.NumberColumn(width="small"),
                "CPU%": st.column_config.ProgressColumn(format="%.1f%%", min_value=0, max_value=100, width="small"),
                "MB": st.column_config.NumberColumn(format="%.1f", width="small"),
                "分类": st.column_config.TextColumn(width="small"),
            },
        )
    else:
        st.info("暂无数据")


# ============================================================
# 入口
# ============================================================
def main():
    # 初始化
    if "selected_log_key" not in st.session_state:
        st.session_state.selected_log_key = None
    if "pending_dialog" not in st.session_state:
        st.session_state.pending_dialog = None

    data = fetch_pm2_data()
    render_sidebar(data)
    render_dashboard()

    # 弹出日志弹窗
    pending = st.session_state.get("pending_dialog")
    if pending:
        st.session_state.pending_dialog = None
        log_dialog(pending["name"], pending["path"])


if __name__ == "__main__":
    main()
