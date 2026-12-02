import torch
from transformers import (
    AutoModelForCausalLM, 
    AutoTokenizer, 
    TrainingArguments, 
    Trainer,
    DataCollatorForSeq2Seq
)
from peft import PeftModel
from datasets import load_dataset
import os 

# ==========================================================
# 0. 全局配置
# ==========================================================

# 显卡检查
print(f"CUDA Available: {torch.cuda.is_available()}")
if torch.cuda.is_available():
    print(f"Device: {torch.cuda.get_device_name(0)}")

# 路径配置
model_id = "Qwen/Qwen1.5-7B" 
stage1_adapter_path = "./bh3_domain_adapter"        
data_file = "moonfineturn_final.jsonl"              
output_dir = "./theresa_role_adapter"               
final_merge_dir = "./Theresa_Luna_Final_v1"         

MAX_SEQ_LENGTH = 4096 

# 加载 Tokenizer
tokenizer = AutoTokenizer.from_pretrained(model_id)
if tokenizer.pad_token is None:
    tokenizer.pad_token = tokenizer.eos_token
tokenizer.padding_side = "right" 

# ==========================================================
# I. 加载模型 (基于阶段 1 成果)
# ==========================================================

print("\n--- 1. 正在加载基座模型 ---")
base_model = AutoModelForCausalLM.from_pretrained(
    model_id,
    torch_dtype=torch.float16,
    device_map="auto",
    # attn_implementation="flash_attention_2" # <--- 已删除这一行，解决报错！
)

# 开启梯度检查点 (省显存)
base_model.gradient_checkpointing_enable() 
base_model.config.use_cache = False 
base_model.enable_input_require_grads() 

print(f"\n--- 2. 挂载第一阶段 Adapter: {stage1_adapter_path} ---")
# is_trainable=True 表示继续训练
model = PeftModel.from_pretrained(
    base_model, 
    stage1_adapter_path,
    is_trainable=True, 
)

model.print_trainable_parameters()

# ==========================================================
# II. 准备第二阶段数据
# ==========================================================

print(f"\n--- 3. 加载训练数据: {data_file} ---")
if not os.path.exists(data_file):
    raise FileNotFoundError(f"找不到 {data_file}！请确认文件名。")

dataset = load_dataset("json", data_files={"train": data_file}, split="train")

def format_and_tokenize(example):
    # 构造 Prompt
    prompt = f"### Instruction:\n{example['instruction']}\n\n### Response (月下):\n{example['output']}{tokenizer.eos_token}"


    
    # 动态 Tokenize：只截断，不 Padding
    tokenized = tokenizer(
        prompt,
        truncation=True,
        max_length=MAX_SEQ_LENGTH,
        padding=False, 
    )
    
    tokenized["labels"] = tokenized["input_ids"].copy()
    return tokenized

print("正在处理数据 (Tokenizing)...")
tokenized_dataset = dataset.map(
    format_and_tokenize,
    remove_columns=dataset.column_names 
)

# 动态 Padding 整理器
data_collator = DataCollatorForSeq2Seq(
    tokenizer=tokenizer,
    padding=True,
    pad_to_multiple_of=8 
)

# ==========================================================
# III. 开始训练 (Stage 2)
# ==========================================================

training_args = TrainingArguments(
    output_dir=output_dir,            
    num_train_epochs=5,              
    
    # --- 针对 5090 的优化 (无 Flash Attention 版) ---
    per_device_train_batch_size=4,   # 保持 4，如果 OOM 改成 2
    gradient_accumulation_steps=4,   
    gradient_checkpointing=True,     
    
    group_by_length=True,            
    tf32=True,                       # 5090 支持 TF32，这个不需要 flash-attn 也能加速！
    
    dataloader_num_workers=0,        
    dataloader_pin_memory=True,
    
    learning_rate=2e-5,              
    logging_steps=5,
    save_strategy="epoch",
    fp16=True,
    optim="adamw_torch",
    remove_unused_columns=False
)

trainer = Trainer(
    model=model,
    args=training_args,
    train_dataset=tokenized_dataset,
    data_collator=data_collator, 
)

print("\n--- 4. 开始第二阶段训练 (注入灵魂) ---")
trainer.train()

print(f"\n--- 5. 保存第二阶段 Adapter 至 {output_dir} ---")
model.save_pretrained(output_dir) 

# ==========================================================
# IV. 合并并保存最终模型
# ==========================================================

print("\n--- 6. 开始合并模型权重 (Merge & Unload) ---")
del trainer
torch.cuda.empty_cache()

final_model = model.merge_and_unload()

print(f"正在保存完整模型到: {final_merge_dir} ...")
final_model.save_pretrained(final_merge_dir, safe_serialization=True)
tokenizer.save_pretrained(final_merge_dir)

print(f"\n✅ 全部完成！你的专属月下已准备好。")
print(f"请运行 inference.py 并将模型路径指向 '{final_merge_dir}' 进行对话。")