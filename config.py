import os
import re
import json

# 指向您的 PM2 配置文件路径
PM2_CONFIG_PATH = r"C:\nssmp\ecosystem.config.js"

def test_parser():
    print(f"正在尝试读取配置文件: {PM2_CONFIG_PATH}")
    
    if not os.path.exists(PM2_CONFIG_PATH):
        print("❌ 错误：找不到 ecosystem.config.js 文件！")
        return

    try:
        with open(PM2_CONFIG_PATH, 'r', encoding='utf-8') as f:
            content = f.read()
            
        print(f"✅ 文件读取成功，大小: {len(content)} 字节")
        print("-" * 50)

        # 模拟 main.py 中的解析逻辑
        apps_raw = content.split('name:')
        
        logs = {}
        
        for i, chunk in enumerate(apps_raw[1:], 1): # 跳过第一个
            print(f"\n🔍 正在分析第 {i} 个应用块...")
            
            # 1. 提取 Name
            name_match = re.search(r'^\s*["\'](.+?)["\']', chunk)
            if not name_match: 
                print("   ⚠️ 没找到应用名称，跳过")
                continue
            
            app_name = name_match.group(1)
            print(f"   🏷️ 应用名称: {app_name}")

            # 2. 提取日志路径
            out_match = re.search(r'out_file:\s*["\'](.+?)["\']', chunk)
            if out_match:
                path = out_match.group(1).replace('\\\\', '\\')
                logs[f"{app_name} (OUT)"] = path
                print(f"   📄 找到日志(OUT): {path}")

            err_match = re.search(r'error_file:\s*["\'](.+?)["\']', chunk)
            if err_match:
                path = err_match.group(1).replace('\\\\', '\\')
                logs[f"{app_name} (ERR)"] = path
                print(f"   📄 找到日志(ERR): {path}")

            # 3. 提取端口 (这就是您刚才最关心的部分)
            # 匹配 args: "..." 中的 --port
            args_match = re.search(r'args:\s*["\'](.+?)["\']', chunk)
            if args_match:
                args_str = args_match.group(1)
                # 正则：查找 --port 后面的数字
                port_match = re.search(r'--port\s+(\d+)', args_str)
                if port_match:
                    print(f"   🔌 找到端口: {port_match.group(1)}")
                else:
                    print("   ⚪ 未在 args 中找到端口信息")

    except Exception as e:
        print(f"❌ 解析过程发生异常: {e}")

    print("-" * 50)
    print("📊 最终生成的日志列表:")
    print(json.dumps(logs, indent=4, ensure_ascii=False))

if __name__ == "__main__":
    test_parser()