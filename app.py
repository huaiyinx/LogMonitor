"""
============================================================================
LogMonitor v5.2 —— 真实 Windows 内存监控 + 每服务重启/停止
============================================================================
  - 侧边栏: selectbox 一键选日志
  - 日志: @st.dialog(width="large") 弹窗模式
  - 仪表盘: @st.fragment(run_every=5) 独立自动刷新
  - 操作: [日志] [重启] [停止] 三个按钮 + 二次确认
  - 资源: 使用 Windows tasklist 获取真实内存占用 (PM2 在 Windows 上报 0b)
============================================================================
"""

import subprocess
import json
import os
import re
import time
from datetime import datetime
from collections import defaultdict
from typing import Dict, List, Optional

import streamlit as st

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
    .service-row {border: 1px solid #e0e0e0; border-radius: 8px; padding: 10px 14px;
        margin-bottom: 6px; background: #fafafa;}
    .service-row:hover {background: #f0f4ff; border-color: #90b4f0;}
    .status-badge-online {color: #1a7f37; font-weight: bold;}
    .status-badge-errored {color: #cf222e; font-weight: bold;}
    .status-badge-stopped {color: #6e7781; font-weight: bold;}
    .cat-core {color: #0969da;}
    .cat-ai {color: #8250df;}
    .cat-infra {color: #1a7f37;}
    .cat-tool {color: #bf8700;}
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
CAT_LABEL = {"core": "核心业务", "ai": "AI 服务", "infra": "基础设施", "tool": "工具", "other": "其他", "custom": "外部"}
STATUS_EMOJI = {"online": "🟢", "errored": "🔴", "stopped": "⏸", "launching": "🟡"}

# ============================================================
# PM2 操作
# ============================================================

def run_pm2(action: str, name: str) -> tuple:
    """执行 PM2 命令，返回 (success: bool, message: str)"""
    cmd = f'"{PM2_CMD}" {action} "{name}"'
    try:
        result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            return True, result.stdout.strip() or f"{action} {name} 成功"
        else:
            return False, result.stderr.strip() or result.stdout.strip() or f"{action} {name} 失败 (code={result.returncode})"
    except subprocess.TimeoutExpired:
        return False, f"操作超时：{action} {name}"
    except Exception as e:
        return False, f"操作异常：{str(e)}"

# ============================================================
# Windows 真实进程内存查询 (PM2 在 Windows 上报 0b)
# ============================================================

def get_windows_process_memory(pids: List[int]) -> Dict[int, float]:
    """
    使用 Windows tasklist 批量查询进程内存 (单位: MB)
    返回 {pid: mem_mb, ...}
    """
    if not pids:
        return {}
    try:
        # tasklist /FO CSV 输出 CSV 格式
        out = subprocess.check_output("tasklist /FO CSV /NH", shell=True, timeout=5)
        text = out.decode("gbk", errors="replace")
        mem_map: Dict[int, float] = {}
        pid_set = set(pids)
        for line in text.splitlines():
            line = line.strip().strip('"')
            if not line:
                continue
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) < 5:
                continue
            try:
                pid = int(parts[1])
            except ValueError:
                continue
            if pid not in pid_set:
                continue
            # parts[4] 是内存使用，格式如 "12,345 K" 或 "1,234,567 K"
            mem_str = parts[4].replace(",", "").replace("K", "").strip()
            try:
                mem_kb = float(mem_str)
                mem_map[pid] = round(mem_kb / 1024, 1)  # KB -> MB
            except ValueError:
                pass
        return mem_map
    except Exception:
        return {}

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


# ============================================================
# 数据层
# ============================================================

@st.cache_data(ttl=3)
def fetch_pm2_data() -> Dict:
    stats_list: List[Dict] = []
    logs_dict: Dict[str, str] = {}
    now_ms = time.time() * 1000

    try:
        output = subprocess.check_output(f'"{PM2_CMD}" jlist', shell=True, timeout=8)
        processes = json.loads(output)
    except Exception as e:
        return {"stats": [], "logs": _load_custom_logs(), "error": str(e)}

    pm2_log = os.path.expanduser("~/.pm2/pm2.log")
    if os.path.exists(pm2_log): logs_dict["PM2 System Log"] = pm2_log

    # 收集所有 PID，批量查询 Windows 真实内存
    all_pids = [p.get("pid", 0) for p in processes if p.get("pid", 0) > 0]
    win_mem = get_windows_process_memory(all_pids)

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

        # PM2 在 Windows 上报的内存不可靠（总是 0b），改用 Windows tasklist
        pm2_mem = proc.get("monit", {}).get("memory", 0)
        real_mem = win_mem.get(pid, 0) if pid > 0 else 0
        mem_mb = real_mem if real_mem > 0 else round(pm2_mem / 1024 / 1024, 1)

        stats_list.append({
            "id": proc.get("pm_id"), "name": name, "status": status,
            "pid": pid, "port": port if port else None, "uptime_s": uptime_s,
            "uptime": _format_uptime(uptime_s), "restart": pm2_env.get("restart_time", 0),
            "mem_mb": mem_mb, "category": SERVICE_CATEGORY.get(name, "other"),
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
    logs = data.get("logs", {})
    stats = data.get("stats", [])
    svc_status = {s["name"]: s.get("status", "unknown") for s in stats}
    pm2_svc_names = {s["name"] for s in stats}

    grouped: Dict[str, List] = defaultdict(list)
    cat_map: Dict[str, str] = {}
    for log_name, log_path in sorted(logs.items()):
        base = re.sub(r"\s*\((OUT|ERR)\)$", "", log_name)
        grouped[base].append((log_name, log_path))
        cat_map[base] = SERVICE_CATEGORY.get(base, "custom" if base not in pm2_svc_names else "other")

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

        current = st.session_state.get("selected_log_key", None)
        if current and current not in options:
            current = None
            st.session_state.selected_log_key = None
            st.session_state.pending_dialog = None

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

        if selected_label != current:
            st.session_state.selected_log_key = selected_label
            ln, lp = options[selected_label]
            # 侧边栏每条都是特定日志文件（OUT或ERR），用旧格式兼容
            st.session_state.pending_dialog = {"name": ln, "path": lp}
            st.rerun()

        st.divider()
        st.caption(f"⏱ {datetime.now().strftime('%H:%M:%S')}")


# ============================================================
# 日志弹窗 (st.dialog)
# ============================================================
@st.dialog("📄 日志查看器", width="large")
def log_dialog(log_name: str, out_path: str = "", err_path: str = ""):
    """弹窗查看日志，支持 OUT / ERR 切换"""

    # ---- 日志类型切换 ----
    log_types = []
    if out_path:
        log_types.append("📄 标准输出 (OUT)")
    if err_path:
        log_types.append("⚠ 错误输出 (ERR)")

    if not log_types:
        st.warning("该服务无可用日志文件")
        return

    # 默认选 ERR（如果有的话），否则 OUT
    default_idx = 0
    if err_path and "ERR" in log_types[0]:
        default_idx = 0
    elif err_path:
        default_idx = log_types.index("⚠ 错误输出 (ERR)")

    picked = st.radio("日志类型", log_types, horizontal=True,
                      index=default_idx, key=f"dlg_type_{log_name}")
    log_path = err_path if "ERR" in picked else out_path

    if not log_path or not os.path.exists(log_path):
        st.warning("该日志文件不存在或路径无效")
        return

    st.caption(f"📂 {log_path}")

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

    # ---- 指标卡片 ----
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("🟢 在线", online, f"/ {total}")
    c2.metric("🔴 异常", errored, delta_color="inverse")
    c3.metric("⏸ 停止", stopped)
    c4.metric("🔄 累计重启", sum(s["restart"] for s in stats))

    st.divider()

    if not stats:
        st.info("暂无 PM2 服务数据")
        return

    # ---- 服务列表（含操作按钮） ----
    # 按分类分组
    grouped: Dict[str, List[Dict]] = defaultdict(list)
    for s in stats:
        grouped[s["category"]].append(s)

    cat_order = ["core", "ai", "infra", "tool", "other"]

    for cat in cat_order:
        items = grouped.get(cat, [])
        if not items:
            continue
        emoji = CAT_EMOJI.get(cat, "⚪")
        label = CAT_LABEL.get(cat, cat)
        with st.expander(f"{emoji} {label} ({len(items)})", expanded=True):
            for svc in items:
                render_service_row(svc, data.get("logs", {}))


def render_service_row(svc: Dict, logs: Dict):
    """渲染单个服务行：信息 + [日志] [重启] [停止] 按钮"""
    name = svc["name"]
    status = svc["status"]
    pid = svc.get("pid", 0)
    port = svc.get("port", "")
    uptime = svc.get("uptime", "")
    mem = svc.get("mem_mb", 0)
    restart_count = svc.get("restart", 0)

    # 状态样式
    if status == "online":
        status_cls = "status-badge-online"
        status_text = "🟢 在线"
    elif status == "errored":
        status_cls = "status-badge-errored"
        status_text = "🔴 异常"
    elif status == "stopped":
        status_cls = "status-badge-stopped"
        status_text = "⏸ 停止"
    else:
        status_cls = "status-badge-stopped"
        status_text = f"⚪ {status}"

    # 内存显示
    if mem > 0:
        mem_str = f" | 内存: {mem:.0f}MB" if mem >= 1 else f" | 内存: {mem*1024:.0f}KB"
    else:
        mem_str = ""

    # 端口显示
    port_str = f":{port}" if port else ""
    pid_str = f"PID:{pid}" if pid and pid > 0 else ""

    # 布局：信息区(左) + 按钮区(右)
    info_col, btn_col = st.columns([5, 2])

    with info_col:
        st.markdown(
            f"**{name}** <span class='{status_cls}'>{status_text}</span>"
            f"<small style='color:#888'> | {port_str} | {pid_str} | 运行: {uptime}{mem_str} | 重启×{restart_count}</small>",
            unsafe_allow_html=True,
        )

    with btn_col:
        bc1, bc2, bc3 = st.columns([1, 1, 1])
        with bc1:
            out_log = logs.get(f"{name} (OUT)", "")
            err_log = logs.get(f"{name} (ERR)", "")
            target_path = err_log or out_log or ""
            if st.button("🔍", key=f"log_{name}", help="查看日志", use_container_width=True):
                if out_log or err_log:
                    st.session_state.pending_dialog = {
                        "name": name,
                        "out_path": out_log,
                        "err_path": err_log,
                    }
                    st.rerun()
                else:
                    st.toast(f"⚠️ {name} 无可用日志文件")

        with bc2:
            if st.button("🔄", key=f"rst_{name}", help="重启服务", use_container_width=True):
                st.session_state[f"confirm_rst_{name}"] = True
                st.rerun()

        with bc3:
            if st.button("⏹", key=f"stop_{name}", help="停止服务", use_container_width=True):
                st.session_state[f"confirm_stop_{name}"] = True
                st.rerun()

    # ---- 确认弹窗：重启 ----
    if st.session_state.get(f"confirm_rst_{name}"):
        confirm_restart(name)

    # ---- 确认弹窗：停止 ----
    if st.session_state.get(f"confirm_stop_{name}"):
        confirm_stop(name)


@st.dialog("🔄 确认重启服务", width="small")
def confirm_restart(name: str):
    st.warning(f"确定要重启 **{name}** 吗？")
    st.caption("重启期间服务将短暂不可用。")

    c1, c2 = st.columns(2)
    with c1:
        if st.button("✅ 确认重启", key=f"do_rst_{name}", use_container_width=True, type="primary"):
            with st.spinner(f"正在重启 {name}..."):
                ok, msg = run_pm2("restart", name)
            if ok:
                st.success(f"✅ {name} 已重启")
            else:
                st.error(f"❌ 重启失败: {msg}")

            # 清理确认状态
            st.session_state.pop(f"confirm_rst_{name}", None)
            # 延迟后刷新
            time.sleep(1)
            st.rerun()

    with c2:
        if st.button("❌ 取消", key=f"cancel_rst_{name}", use_container_width=True):
            st.session_state.pop(f"confirm_rst_{name}", None)
            st.rerun()


@st.dialog("⏹ 确认停止服务", width="small")
def confirm_stop(name: str):
    st.error(f"确定要停止 **{name}** 吗？")
    st.caption("停止后服务将完全下线，需要手动重启。")

    c1, c2 = st.columns(2)
    with c1:
        if st.button("⏹ 确认停止", key=f"do_stop_{name}", use_container_width=True, type="primary"):
            with st.spinner(f"正在停止 {name}..."):
                ok, msg = run_pm2("stop", name)
            if ok:
                st.success(f"✅ {name} 已停止")
            else:
                st.error(f"❌ 停止失败: {msg}")

            st.session_state.pop(f"confirm_stop_{name}", None)
            time.sleep(1)
            st.rerun()

    with c2:
        if st.button("❌ 取消", key=f"cancel_stop_{name}", use_container_width=True):
            st.session_state.pop(f"confirm_stop_{name}", None)
            st.rerun()


# ============================================================
# 入口
# ============================================================
def main():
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
        # 兼容旧格式（侧边栏：单路径）和新格式（服务行按钮：OUT+ERR）
        out = pending.get("out_path", "")
        err = pending.get("err_path", "")
        if not out and not err:
            # 旧格式：path 字段
            path = pending.get("path", "")
            if path:
                log_dialog(pending["name"], path, "")
            else:
                st.toast("⚠️ 无可用日志")
        else:
            log_dialog(pending["name"], out, err)


if __name__ == "__main__":
    main()
