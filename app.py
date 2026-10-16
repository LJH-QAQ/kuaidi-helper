"""招聘信息整理最小示例"""
import os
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
task = "请从下面的快递取件信息中提取以下字段：快递编号、快递驿站、收件人、取件码。只依据原文，不补充信息，缺失字段填\"无\"。按如下格式逐行输出，每行一个字段，不要输出额外说明：\ntracking_number:快递编号\nstation:快递驿站\nrecipient:收件人\npickup_code:取件码"

# 沿用项目1 S1教学编写样例，机构和招聘内容均为虚构。
# 多条快递取件信息，来自不同驿站
input_texts = [
    "【菜鸟驿站】您的快递已到达东华路12号菜鸟驿站。快递编号：SF1023847592，收件人：李华，取件码：6-3-A18。请于3日内凭码取件。",
    "【丰巢快递柜】您的快递已放入小区南门丰巢柜。快递编号：YT0098765432，收件人：王芳，取件码：8842。请于24小时内取件。",
    "【菜鸟驿站】您的快递已到达东华路12号菜鸟驿站。快递编号：JD5566778899，收件人：张伟，取件码：3-2-B07。请于3日内凭码取件。",
    "【丰巢快递柜】您的快递已放入小区南门丰巢柜。快递编号：ZTO3344556677，收件人：刘洋，取件码：6613。请于24小时内取件。",
    "【丰巢快递柜】您的快递已放入小区南门丰巢柜。快递编号：STO7788990011，收件人：陈静，取件码：2257。请于24小时内取件。",
]


def parse_output(text):
    """将模型逐行输出解析为字典"""
    result = {}
    for line in text.strip().splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            result[key.strip()] = value.strip()
    return result


# ③ 逐条发出请求，收集结果
all_packages = []
for i, input_text in enumerate(input_texts, 1):
    messages = [
        {"role": "system", "content": task},
        {"role": "user", "content": input_text},
    ]
    response = client.chat.completions.create(model=model, messages=messages)
    output_text = response.choices[0].message.content
    info = parse_output(output_text)
    all_packages.append(info)
    print(f"--- 快递{i} ---")
    print(output_text)
    print()

# ④ 按驿站分组汇总
stations = {}
for pkg in all_packages:
    station = pkg.get("station", "未知驿站")
    stations.setdefault(station, []).append(pkg)

print("=" * 40)
print("快递驿站分组汇总")
print("=" * 40)
for station, packages in stations.items():
    numbers = "、".join(p.get("tracking_number", "无") for p in packages)
    print(f"{station}：共{len(packages)}件 — {numbers}")
print("=" * 40)
