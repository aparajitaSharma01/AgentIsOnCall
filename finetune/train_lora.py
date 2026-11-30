"""LoRA / QLoRA fine-tuning of a small open model on distilled trajectories.

Loss is computed ONLY on the assistant turns (the agent's thoughts, tool
calls and final diagnosis), never on the system prompt or tool observations.

    pip install -r finetune/requirements.txt
    python finetune/train_lora.py --data data/sft/train.jsonl --out adapters/agentisoncall-lora --qlora

Fits a 7-8B model on one 24 GB GPU with --qlora (Colab L4/A100).
"""
import argparse
import json
import math
import random

import torch
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
from transformers import (AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, Trainer,
                          TrainingArguments)


def build_example(tok, messages, max_len):
    """Token ids + labels with everything except assistant turns masked to -100."""
    full = tok.apply_chat_template(messages, tokenize=True)
    if len(full) > max_len:
        return None, "too_long"
    labels = [-100] * len(full)
    for i, m in enumerate(messages):
        if m["role"] != "assistant":
            continue
        prefix = tok.apply_chat_template(messages[:i], tokenize=True, add_generation_prompt=True)
        upto = tok.apply_chat_template(messages[: i + 1], tokenize=True)
        if full[: len(upto)] != upto or upto[: len(prefix)] != prefix:
            return None, "template_not_prefix"
        for j in range(len(prefix), len(upto)):
            labels[j] = full[j]
    return {"input_ids": full, "labels": labels}, None


class Collator:
    def __init__(self, pad_id):
        self.pad = pad_id

    def __call__(self, batch):
        n = max(len(b["input_ids"]) for b in batch)
        ids = torch.full((len(batch), n), self.pad, dtype=torch.long)
        lab = torch.full((len(batch), n), -100, dtype=torch.long)
        att = torch.zeros((len(batch), n), dtype=torch.long)
        for i, b in enumerate(batch):
            L = len(b["input_ids"])
            ids[i, :L] = torch.tensor(b["input_ids"])
            lab[i, :L] = torch.tensor(b["labels"])
            att[i, :L] = 1
        return {"input_ids": ids, "labels": lab, "attention_mask": att}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--data", required=True)
    p.add_argument("--model", default="Qwen/Qwen2.5-7B-Instruct")
    p.add_argument("--out", default="adapters/agentisoncall-lora")
    p.add_argument("--epochs", type=float, default=2)
    p.add_argument("--lr", type=float, default=2e-4)
    p.add_argument("--r", type=int, default=16)
    p.add_argument("--alpha", type=int, default=32)
    p.add_argument("--dropout", type=float, default=0.05)
    p.add_argument("--max-len", type=int, default=12288)
    p.add_argument("--grad-accum", type=int, default=8)
    p.add_argument("--qlora", action="store_true")
    p.add_argument("--val-frac", type=float, default=0.05)
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args()

    tok = AutoTokenizer.from_pretrained(a.model)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    rows = [json.loads(l) for l in open(a.data) if l.strip()]
    data, skipped = [], {}
    for r in rows:
        ex, why = build_example(tok, r["messages"], a.max_len)
        if ex:
            data.append(ex)
        else:
            skipped[why] = skipped.get(why, 0) + 1
    print(f"{len(data)} examples ({skipped or 'none'} skipped); "
          f"mean length {sum(len(d['input_ids']) for d in data) / max(1, len(data)):.0f} tokens")
    random.Random(a.seed).shuffle(data)
    n_val = max(1, int(len(data) * a.val_frac)) if len(data) > 20 else 0
    val, train = data[:n_val], data[n_val:]

    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
                               bnb_4bit_compute_dtype=torch.bfloat16) if a.qlora else None
    model = AutoModelForCausalLM.from_pretrained(a.model, torch_dtype=torch.bfloat16, quantization_config=quant,
                                                 device_map="auto", attn_implementation="sdpa")
    if a.qlora:
        model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True)
    else:
        model.gradient_checkpointing_enable()
    model.config.use_cache = False
    model = get_peft_model(model, LoraConfig(
        r=a.r, lora_alpha=a.alpha, lora_dropout=a.dropout, bias="none", task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]))
    model.print_trainable_parameters()

    steps_per_epoch = math.ceil(len(train) / a.grad_accum)
    args = TrainingArguments(
        output_dir=a.out, num_train_epochs=a.epochs, learning_rate=a.lr, per_device_train_batch_size=1,
        gradient_accumulation_steps=a.grad_accum, lr_scheduler_type="cosine", warmup_ratio=0.05,
        logging_steps=max(1, steps_per_epoch // 10), bf16=True, save_strategy="epoch",
        eval_strategy="epoch" if val else "no", per_device_eval_batch_size=1, report_to="none",
        gradient_checkpointing=True, seed=a.seed, remove_unused_columns=False)
    Trainer(model=model, args=args, train_dataset=train, eval_dataset=val or None,
            data_collator=Collator(tok.pad_token_id)).train()
    model.save_pretrained(a.out)
    tok.save_pretrained(a.out)
    print(f"adapter saved to {a.out}")


if __name__ == "__main__":
    main()
