import json
import os

# 1. 配置文件路径
input_file = "moonfineturn_raw.jsonl"  # 你的原始文件名
output_file = "moonfineturn_final.jsonl" # 清洗后的输出文件名

def extract_json_objects(text):
    """
    使用原始解码器流式读取，能够处理：
    1. 标准 JSONL
    2. 包含在 [...] 中的 JSON 数组
    3. 多个 [...] 拼接的内容
    4. 或者是 Pretty-printed (多行) 的 JSON
    """
    decoder = json.JSONDecoder()
    pos = 0
    results = []
    
    total_len = len(text)
    
    while pos < total_len:
        # 跳过空白字符
        try:
            while pos < total_len and text[pos].isspace():
                pos += 1
            if pos >= total_len:
                break
            
            # 尝试解码 JSON 对象
            obj, end = decoder.raw_decode(text[pos:])
            
            # 如果解析出来是列表，这就把列表里的东西都拿出来
            if isinstance(obj, list):
                for item in obj:
                    if isinstance(item, dict) and 'instruction' in item and 'output' in item:
                        results.append(item)
            # 如果解析出来是字典（单个数据）
            elif isinstance(obj, dict):
                if 'instruction' in obj and 'output' in obj:
                    results.append(obj)
            
            pos += end
            
        except json.JSONDecodeError:
            # 如果当前位置解析失败（可能是逗号、括号等残留），向前移动一格继续尝试
            pos += 1
            
    return results

# 2. 开始处理
print(f"正在读取 {input_file} ...")

try:
    with open(input_file, 'r', encoding='utf-8') as f:
        content = f.read()
        
    # 暴力提取
    data = extract_json_objects(content)
    
    print(f"提取完成！共找到 {len(data)} 条有效对话。")
    
    # 3. 保存为标准的单行 JSONL 格式
    if data:
        with open(output_file, 'w', encoding='utf-8') as f:
            for item in data:
                # 确保格式统一，且不包含多余空格
                json_line = json.dumps(item, ensure_ascii=False)
                f.write(json_line + '\n')
        
        print(f"✅ 完美修复！已保存至: {output_file}")
        print(f"请在训练代码中将文件名修改为: {output_file}")
    else:
        print("❌ 警告：未提取到任何有效数据，请检查源文件内容是否为空。")

except FileNotFoundError:
    print(f"❌ 找不到文件: {input_file}")
except Exception as e:
    print(f"❌ 发生未知错误: {e}")