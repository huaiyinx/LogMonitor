module.exports = {
  apps : [{
    // 1. 在 PM2 列表中显示的名字
    name: "LogMonitor",

    // 2. 启动命令的核心：使用 uv
    script: "C:\\nssmp\\uv.exe", 

    // 3. 具体的参数：启动 uvicorn，监听 9999 端口
    args: "run uvicorn main:app --host 0.0.0.0 --port 9999",

    // 4. 项目所在的绝对路径 (请确认您的文件夹叫 LogMonitor)
    cwd: "C:\\nssmp\\LogMonitor",

    // 5. 告诉 PM2 这是一个二进制程序，不需要 node 解释器
    interpreter: "none",

    // 6. 环境变量设置 (解决 Windows 中文乱码的关键！)
    env: {
      "PYTHONIOENCODING": "utf-8",
      "LANG": "C.UTF-8"
    },

    // 7. 监控与重启策略
    autorestart: true,        // 崩溃自动重启
    watch: false,             // 关闭文件变动监控 (生产环境建议关闭)
    max_memory_restart: "300M", // 如果内存超过 300M 自动重启

    // 8. 监控服务本身的日志路径 (不是它监控的日志，是它自己的运行日志)
    log_date_format: "YYYY-MM-DD HH:mm:ss",
    error_file: "C:\\nssmp\\LogMonitor\\logs\\monitor_error.log",
    out_file:   "C:\\nssmp\\LogMonitor\\logs\\monitor_out.log"
  }]
}