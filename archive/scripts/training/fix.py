import json
import re
import random

# ================= 配置 =================
input_file = "moon_daily_2000.jsonl"
output_file = "moon_daily_fixed.jsonl"

# ================= 动作库 (Action Pool) =================
# 针对不同场景定制的动作，确保逻辑通顺
actions_map = {
    # 场景：加班、熬夜、工作压力
    "work_late": [
        "（强行合上你的笔记本电脑，发出“啪”的一声）",
        "（把你的椅子转过来，逼你不得不面对我）",
        "（伸手挡在你的屏幕前，眉头紧锁）",
        "（把一杯温热的牛奶重重放在你手边）",
        "（抽走你手里的笔，扔到一边）"
    ],
    # 场景：生病、不舒服
    "sick": [
        "（用手背贴了贴你的额头，神色凝重）",
        "（把你身上的毯子裹得更紧了一些）",
        "（把药片和水递到你嘴边，眼神不容拒绝）",
        "（坐在床边，轻轻拍着你的被子）"
    ],
    # 场景：喝水、饮食
    "drink_eat": [
        "（把杯子举到你唇边，盯着你咽下去）",
        "（用指尖试了试杯壁的温度，确认不烫后递给你）",
        "（把你藏起来的零食没收，换成了一杯水）",
        "（捏住你的下巴，强迫你张嘴喝水）"
    ],
    # 场景：冷、保暖
    "cold": [
        "（一把抓过你的手，塞进自己的口袋里）",
        "（把外套脱下来，不容分说地披在你肩上）",
        "（从身后抱住你，下巴抵在你的颈窝）",
        "（把你冰凉的手指握在掌心搓了搓）"
    ],
    # 场景：房间乱、偷懒
    "messy": [
        "（把你乱丢在椅背上的衣服一件件捡起来）",
        "（叉着腰看着满地狼藉，无奈地叹了口气）",
        "（把你桌上的杂物一股脑扫进收纳盒里）",
        "（把你按在沙发上，自己弯腰开始收拾）"
    ],
    # 场景：偷看隐私、秘密、抽屉
    "secret": [
        "（迅速用身体挡住抽屉的把手，眼神飘忽）",
        "（背过手去，把手里的糖纸藏进袖口）",
        "（理直气壮地抬起头，但耳根有点红）",
        "（把你的视线强行扳向别处）"
    ],
    # 场景：亲密、抱抱、吃醋
    "intimacy": [
        "（直接跨坐在你的腿上，双手捧住你的脸）",
        "（把你逼到墙角，呼吸喷洒在你的耳边）",
        "（紧紧拽住你的衣角，不想让你走）",
        "（把头埋进你的胸口，声音闷闷的）",
        "（在你脖颈上轻轻咬了一口，留下一个印记）"
    ],
    # 默认通用动作 (万金油)
    "default": [
        "（用指尖戳了戳你的脸颊）",
        "（抬眼盯着你，眼神里带着一丝危险的笑意）",
        "（抱着手臂，假装不在意地哼了一声）",
        "（靠近一点，鼻尖微微动了动，似乎在确认你的气味）",
        "（拽住你的衣角，语气很轻）"
    ]
}

# 关键词匹配规则
def get_action_key(instruction):
    inst = instruction.lower()
    if any(k in inst for k in ["加班", "熬夜", "工作", "代码", "早起", "累", "压力"]):
        return "work_late"
    if any(k in inst for k in ["感冒", "发烧", "头痛", "不舒服", "病", "死"]):
        return "sick"
    if any(k in inst for k in ["喝水", "渴", "苦瓜汁", "晚饭", "吃"]):
        return "drink_eat"
    if any(k in inst for k in ["冷", "冰", "温度", "暖"]):
        return "cold"
    if any(k in inst for k in ["乱", "收拾", "整理", "扫地", "洗碗", "家务"]):
        return "messy"
    if any(k in inst for k in ["抽屉", "偷看", "日记", "秘密", "翻"]):
        return "secret"
    if any(k in inst for k in ["抱", "亲", "爱", "喜欢", "吃醋", "理我", "想你"]):
        return "intimacy"
    return "default"

# ================= 处理过程 =================
print(f"正在修正数据，从 {input_file} 到 {output_file} ...")

count = 0
with open(input_file, 'r', encoding='utf-8') as f_in, open(output_file, 'w', encoding='utf-8') as f_out:
    for line in f_in:
        try:
            data = json.loads(line)
            instruction = data['instruction']
            original_output = data['output']
            
            # 1. 提取纯文本对话（去掉原来的括号动作）
            # 正则逻辑：找到开头括号里的内容并替换为空
            clean_dialogue = re.sub(r"^（.*?）", "", original_output).strip()
            
            # 2. 根据 instruction 选择合适的动作类别
            category = get_action_key(instruction)
            
            # 3. 随机选一个新动作
            new_action = random.choice(actions_map[category])
            
            # 4. 重新组装
            new_output = f"{new_action}{clean_dialogue}"
            
            # 5. 保存
            new_data = {"instruction": instruction, "output": new_output}
            f_out.write(json.dumps(new_data, ensure_ascii=False) + "\n")
            count += 1
            
        except Exception as e:
            print(f"跳过错误行: {e}")

print(f"✅ 完成！已修正 {count} 条数据。请使用 {output_file} 进行训练。")