"""招聘信息整理最小示例"""
# ======================================================================
# 项目说明：招聘信息整理最小示例
# ----------------------------------------------------------------------
# 这个项目演示了如何调用大语言模型（LLM）API来处理文本任务。
# 具体来说，它把一段招聘信息发给AI，让AI用一句话概括出来。
# 全程只用 Python 标准库 + 第三方库，没有 Web 界面，适合初学者。
# ======================================================================

# ---------- 第1步：导入需要用到的库（import）----------
# "import" 相当于 "把工具箱搬过来"

import os  # Python 自带的"操作系统工具箱"，用来读写环境变量、文件路径等
import json  # Python 自带的"JSON 工具箱"，用来把 AI 返回的 JSON 字符串解析成 Python 字典
from pathlib import Path  # 专门处理文件路径的工具，比用字符串拼路径更安全
from dotenv import load_dotenv  # 第三方库：从 .env 文件中读取密钥配置
from openai import OpenAI  # 第三方库：OpenAI 官方 SDK，用来和 AI 模型通信

# ---------- 第2步：加载配置（密钥）----------
# 为什么要放在 .env 文件里？
#   因为 API 密钥（api_key）是隐私信息，直接写在代码里会被意外泄露。
#   所以我们用 .env 文件存密钥，代码运行时再从那里读取。

# load_dotenv() 的作用：把 .env 文件里的内容"注入"到操作系统的环境变量中。
# Path(__file__).with_name(".env") 的意思：找到"和当前脚本同一个文件夹下的 .env 文件"。
# override=False 的意思：如果系统环境变量里已经有这些值了，就不覆盖，让系统级配置优先。
load_dotenv(Path(__file__).with_name(".env"), override=False)

# 定义一个元组（tuple），列出我们"必须要有"的三个配置项的名字
# COURSE_API_KEY  ：你的 AI 平台提供的密钥（类似密码）
# COURSE_BASE_URL ：AI 平台的接口地址（不同平台地址不同）
# COURSE_MODEL    ：你想调用的模型名称（比如 gpt-4、deepseek-chat 等）
required = ("COURSE_API_KEY", "COURSE_BASE_URL", "COURSE_MODEL")

# 用列表推导式（list comprehension）找出"缺失"的配置项
# os.environ.get(name, "")：从环境变量中读取，读不到就返回空字符串 ""
# .strip()：去掉首尾的空白字符（防止用户不小心写了空格）
missing = [name for name in required if not os.environ.get(name, "").strip()]

# 如果有缺失项，就直接退出程序并报错，而不是带着错误往下跑
if missing:
    raise SystemExit("缺少配置：" + "、".join(missing) + "。请按示例运行说明配置，不展示密钥。")

# ---------- 第3步：创建 AI 客户端（client）----------
# 把客户端想象成"遥控器"，它知道怎么和 AI 平台对话。
# 创建客户端时需要告诉它三件事：你是谁（密钥）、去哪找（地址）、找哪个模型。

client = OpenAI(
    api_key=os.environ["COURSE_API_KEY"],   # 密钥：从环境变量中读取，绝对不要硬编码
    base_url=os.environ["COURSE_BASE_URL"], # 接口地址：不同 AI 平台的地址不同
    timeout=30.0,   # 超时时间：如果 AI 超过 30 秒没回复，就认定连接失败
    max_retries=0,  # 重试次数：失败后不自动重试（便于初学者看到真实错误）
)

# ---------- 第4步：准备要发送的内容 ----------

# ① 取出模型名称
model = os.environ["COURSE_MODEL"]

# ② 定义"任务说明"和"待处理的输入文字"
# 在 AI 对话 API 中，消息分为两种角色：
#   - system（系统）：告诉 AI "你应该做什么"，类似老师给学生布置作业
#   - user（用户）  ：真正要处理的内容

# system prompt 的设计要点：
#   1. 给 AI 一个"角色"——让它知道自己是谁
#   2. 列出明确的"任务目标"——要提取哪些字段
#   3. 加上"约束规则"——防止 AI 乱发挥
#   4. 规定"输出格式"——这里要求只输出 JSON，方便代码解析
#   5. 给一个"示例"——AI 看了就知道格式长什么样
task = """你是一个招聘信息整理助手。你的任务是从用户提供的招聘信息文本中，
提取以下 4 个字段：

1. company   —— 公司/机构名称
2. position  —— 招聘的岗位名称
3. education —— 学历要求（如：大专及以上、本科、硕士等）
4. skills    —— 技能要求（多条用顿号分隔）

规则：
- 严格依据原文，不要猜测或补充原文没有的信息
- 如果某个字段在原文中没有提到，填"未提及"
- 只输出 JSON，不要输出任何其他文字（不要加解释、不要加 markdown 代码块）

输出格式示例：
{"company":"青禾数智工作室","position":"数据整理助理","education":"大专及以上","skills":"熟练使用Excel、能够使用Python处理表格数据"}"""
# 从终端读取用户输入：程序运行后会停下来等你敲字，按回车提交
# input() 括号里是"提示语"，会先打印在屏幕上再等待输入
# 注意：input() 一次只能读一行，招聘信息较长时可以先粘贴成一行再回车
input_text = input("请输入招聘信息（按回车提交）：")

# 空输入检查：放在发送请求之前，省下一次 API 调用（调用是要花钱/花额度的）
# input_text.strip() 会去掉首尾所有空白字符（空格、换行、制表符）：
#   - 如果去掉后什么都不剩，说明用户输入的是"空内容"，没必要发给 AI
#   - not 一个空字符串的结果是 True，所以 if 成立时就说明输入为空
if not input_text.strip():
    raise SystemExit("输入为空，本次不发送请求。请重新运行并输入招聘信息。")

# 组装消息列表（list）：这是发给 AI 的完整对话
messages = [
    {"role": "system", "content": task},   # 第1条：系统指令（任务说明）
    {"role": "user", "content": input_text}, # 第2条：用户输入（招聘信息）
]

# ---------- 第5步：发送请求并获取结果 ----------

# ③ 发送请求：调用 chat.completions.create() 方法
# 这个方法会向 AI 平台发送 HTTP 请求，并等待返回结果。
# 参数 model=model 指定用哪个模型，messages=messages 就是刚才组装的对话。
response = client.chat.completions.create(model=model, messages=messages)

# ④ 从返回结果中"抠"出我们想要的 AI 回答
# response 是一个复杂的对象，AI 的实际回答藏在这里：
#   response.choices   -> 所有候选回答的列表（choices = 选择）
#   [0]                -> 取第一个（通常只有一个候选）
#   .message           -> 消息对象
#   .content           -> 消息的正文（这才是 AI 说的话）
output_text = response.choices[0].message.content

# 先把 AI 原始输出打印出来（调试用，出问题时能看到 AI 到底回了什么）
print("—— AI 原始输出 ——")
print(output_text)
print()

# 用 json.loads() 把 JSON 字符串转换成 Python 字典
# 这样我们就能用 result['company'] 这样的方式取每个字段了
# 注意：AI 偶尔会在 JSON 外面包一层 ```json ... ```，这里加个容错处理
result = None
try:
    # 尝试直接解析
    result = json.loads(output_text)
except json.JSONDecodeError:
    # 如果直接解析失败，尝试去掉前后的 ```json 和 ``` 再解析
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
