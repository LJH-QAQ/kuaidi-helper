"""AI 提取核心逻辑

职责：
1. 读取 .env 配置、创建 AI 客户端（模块加载时执行一次）
2. 定义 AI 提取的 system prompt
3. 对外暴露 extract_job_info(text) 函数：
   输入一段招聘文本，调用大模型提取 5 个字段，返回 Python 字典
"""

# ---------- 导入需要的库 ----------
import os  # 操作系统工具箱：读环境变量
import json  # JSON 工具箱：解析 AI 返回的 JSON 字符串
from pathlib import Path  # 安全处理文件路径
from dotenv import load_dotenv  # 从 .env 文件加载密钥
from openai import OpenAI  # OpenAI 官方 SDK

# ======================================================================
# 模块级初始化（import 本文件时只执行一次）
# ======================================================================

# ---------- 加载配置（.env 在项目根目录）----------
# extractor.py 位于 core/ 子文件夹，.env 在项目根目录，
# 所以要从 extractor.py (__file__) 往上一级 (.parent) 再找 .env
# __file__       -> e:\zpzs\core\extractor.py
# .parent        -> e:\zpzs\core\
# .parent.parent -> e:\zpzs\    （项目根目录）
_env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(_env_path, override=False)

# ---------- 检查必需的三个配置项 ----------
required = ("COURSE_API_KEY", "COURSE_BASE_URL", "COURSE_MODEL")
missing = [name for name in required if not os.environ.get(name, "").strip()]
if missing:
    raise SystemExit(
        "缺少配置：" + "、".join(missing) + "。请按示例运行说明配置，不展示密钥。"
    )

# ---------- 创建 AI 客户端（遥控器）----------
client = OpenAI(
    api_key=os.environ["COURSE_API_KEY"],
    base_url=os.environ["COURSE_BASE_URL"],
    timeout=30.0,
    max_retries=0,
)

# ---------- 取出模型名称 ----------
model = os.environ["COURSE_MODEL"]

# ---------- AI 提取要求（system prompt）----------
# 这段完整复制自原来的 app.py，一字未改
TASK = """你是一个招聘信息整理助手。你的任务是从用户提供的招聘信息文本中，
提取以下 5 个字段：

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
{"company":"青禾数智工作室","position":"数据整理助理","education":"大专及以上","skills":"熟练使用Excel、能够使用Python处理表格数据","location":"南城"}"""

# ======================================================================
# 对外 API：供 app.py 调用的唯一函数
# ======================================================================

def extract_job_info(input_text: str) -> dict:
    """从招聘信息文本中提取结构化字段。

    参数：
        input_text：用户输入的招聘信息原文

    返回：
        一个 Python 字典，包含 5 个 key：
        {"company": ..., "position": ..., "education": ..., "skills": ..., "location": ...}

    异常：
        json.JSONDecodeError：AI 返回的内容无法解析为 JSON 时抛出
        （由调用方捕获处理）
    """
    # 组装发给 AI 的对话
    messages = [
        {"role": "system", "content": TASK},        # 系统指令（任务说明）
        {"role": "user", "content": input_text},    # 用户输入（招聘原文）
    ]

    # 调用大模型
    response = client.chat.completions.create(model=model, messages=messages)

    # 从返回结果中抠出 AI 说的话
    # response.choices[0].message.content 是 AI 回复的正文
    output_text = response.choices[0].message.content

    # 把 AI 返回的 JSON 字符串解析成 Python 字典
    # 容错处理：AI 偶尔会在 JSON 外面包一层 ```json ... ```
    try:
        return json.loads(output_text)
    except json.JSONDecodeError:
        cleaned = output_text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            cleaned = "\n".join(lines[1:-1]).strip()
        return json.loads(cleaned)