"""招聘信息整理最小示例"""
import os
import json
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI

# 安全配置：同目录.env仅留本机；已有环境变量优先。
load_dotenv(Path(__file__).with_name(".env"), override=False)
required = ("COURSE_API_KEY", "COURSE_BASE_URL", "COURSE_MODEL")
missing = [name for name in required if not os.environ.get(name, "").strip()]
if missing:
    raise SystemExit("缺少配置：" + "、".join(missing) + "。请按示例运行说明配置，不展示密钥。")

# 建立客户端尚未发出请求。
client = OpenAI(
    api_key=os.environ["COURSE_API_KEY"],
    base_url=os.environ["COURSE_BASE_URL"],
    timeout=30.0,
    max_retries=0,
)

# ① 模型标识
model = os.environ["COURSE_MODEL"]

# ② 任务消息
# V2：在原有四字段基础上新增“工作地点”，并同步更新字段清单、缺失规则与 JSON 示例。
task = """你是一个招聘信息整理助手。请从用户提供的招聘信息文本中，提取以下 5 个字段：

1. company   —— 公司/机构名称
2. position  —— 招聘的岗位名称
3. education —— 学历要求（如：大专及以上、本科、硕士等）
4. skills    —— 技能要求（多条用顿号分隔）
5. location  —— 工作地点

规则：
- 严格依据原文，不要猜测或补充原文没有的信息
- 如果某个字段在原文中没有提到，填"未提及"
- 只输出 JSON，不要输出任何其他文字（不要加解释、不要加 markdown 代码块）

输出格式示例：
{"company":"青禾数智工作室","position":"数据整理助理","education":"大专及以上","skills":"熟练使用Excel、能够使用Python处理表格数据","location":"深圳市南山区"}"""

# 从终端读取用户输入：按回车提交
input_text = input("请输入招聘信息（按回车提交）：")

# 空输入检查，避免白白调用一次 API
if not input_text.strip():
    raise SystemExit("输入为空，本次不发送请求。请重新运行并输入招聘信息。")

messages = [
    {"role": "system", "content": task},
    {"role": "user", "content": input_text},
]

# ③ 发送请求并取回 AI 原始输出
response = client.chat.completions.create(model=model, messages=messages)
output_text = response.choices[0].message.content

print("—— AI 原始输出 ——")
print(output_text)
print()

# ④ 解析 JSON；AI 偶尔会包一层 ```json，这里做一次容错
result = None
try:
    result = json.loads(output_text)
except json.JSONDecodeError:
    cleaned = output_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(lines[1:-1]).strip()
    result = json.loads(cleaned)

# 逐字段打印，清晰好看
print("—— 结构化提取结果 ——")
print(f"公司：{result['company']}")
print(f"岗位：{result['position']}")
print(f"学历：{result['education']}")
print(f"技能：{result['skills']}")
print(f"工作地点：{result['location']}")
