import os
import re
import time
from datetime import datetime
os.environ["CUDA_VISIBLE_DEVICES"] = "3"
import torch
from transformers import AutoModel, AutoTokenizer
import gradio as gr
import mdtex2html
import platform
from transformers import AutoTokenizer, AutoModel
from utility.utils import config_dict
from utility.loggers import logger
from sentence_transformers import util
from local_database import db_operate
from utils import obtain_sql, retrieval_related_table, execute_sql
from prompt import query_template, chatbot_prompt
from history_db import history_db


tokenizer = AutoTokenizer.from_pretrained("./ChatGlm-6b", trust_remote_code=True)
model = AutoModel.from_pretrained("./ChatGlm-6b", trust_remote_code=True).half().cuda()
model = model.eval()


"""Override Chatbot.postprocess"""

def postprocess(self, y):
    if y is None:
        return []
    for i, (message, response) in enumerate(y):
        y[i] = (
            None if message is None else mdtex2html.convert((message)),
            None if response is None else mdtex2html.convert(response),
        )
    return y

gr.Chatbot.postprocess = postprocess

def parse_text(text):
    """copy from https://github.com/GaiZhenbiao/ChuanhuChatGPT/"""
    lines = text.split("\n")
    lines = [line for line in lines if line != ""]
    count = 0
    for i, line in enumerate(lines):
        if "```" in line:
            count += 1
            items = line.split('`')
            if count % 2 == 1:
                lines[i] = f'<pre><code class="language-{items[-1]}">'
            else:
                lines[i] = f'<br></code></pre>'
        else:
            if i > 0:
                if count % 2 == 1:
                    line = line.replace("`", "\`")
                    line = line.replace("<", "&lt;")
                    line = line.replace(">", "&gt;")
                    line = line.replace(" ", "&nbsp;")
                    line = line.replace("*", "&ast;")
                    line = line.replace("_", "&lowbar;")
                    line = line.replace("-", "&#45;")
                    line = line.replace(".", "&#46;")
                    line = line.replace("!", "&#33;")
                    line = line.replace("(", "&#40;")
                    line = line.replace(")", "&#41;")
                    line = line.replace("$", "&#36;")
                lines[i] = "<br>"+line
    text = "".join(lines)
    return text


def predict(input, chatbot, history):
    max_length = 2048
    top_p = 0.7
    temperature = 0.2
    dboperate = db_operate(config_dict['db_path'])
    input_prompt = chatbot_prompt
    input_prompt = retrieval_related_table(input_prompt, input, history, top_k=3)
    input_prompt += query_template
    query = input_prompt.replace("<user_input>", input)
    chatbot.append((parse_text(input), ""))
    
    start_time = time.time()
    response, history = model.chat(tokenizer, query, history=history, max_length=max_length, top_p=top_p,temperature=temperature)
    execution_time = f"{time.time() - start_time:.2f}s"
    
    chatbot[-1] = (parse_text(input), parse_text(response))
    generated_sql = obtain_sql(response)
    chatbot = execute_sql(generated_sql, chatbot, dboperate)
    
    history_db.add_history(
        natural_language=input,
        generated_sql=generated_sql,
        execution_time=execution_time
    )
    
    return chatbot, history, refresh_history_list(), refresh_favorites_list()


def reset_user_input():
    return gr.update(value='')


def reset_state():
    return [], []


def format_history_item(item, show_favorite=True):
    favorite_icon = "⭐ " if item['is_favorite'] else "   "
    created_at = item['created_at']
    natural_language = item['natural_language'][:50] + "..." if len(item['natural_language']) > 50 else item['natural_language']
    sql_preview = item['generated_sql'][:40] + "..." if item['generated_sql'] and len(item['generated_sql']) > 40 else (item['generated_sql'] or "N/A")
    execution_time = item['execution_time'] or "N/A"
    
    if show_favorite:
        return f"{favorite_icon}[{item['id']}] {created_at}\n自然语言: {natural_language}\nSQL: {sql_preview}\n执行时间: {execution_time}"
    else:
        return f"[{item['id']}] {created_at}\n自然语言: {natural_language}\nSQL: {sql_preview}\n执行时间: {execution_time}"


def get_history_list():
    history_items = history_db.get_all_history(limit=50)
    return [format_history_item(item) for item in history_items] if history_items else ["暂无历史记录"]


def get_favorites_list():
    favorite_items = history_db.get_favorites(limit=50)
    return [format_history_item(item) for item in favorite_items] if favorite_items else ["暂无收藏记录"]


def refresh_history_list():
    return gr.update(choices=get_history_list(), value=None)


def refresh_favorites_list():
    return gr.update(choices=get_favorites_list(), value=None)


def parse_history_id_from_selection(selection):
    if not selection:
        return None
    match = re.search(r'\[(\d+)\]', selection)
    if match:
        return int(match.group(1))
    return None


def reuse_history_item(selection, chatbot, history):
    history_id = parse_history_id_from_selection(selection)
    if not history_id:
        return chatbot, history, gr.update(value=''), "请选择有效的历史记录"
    
    item = history_db.get_history(history_id)
    if not item:
        return chatbot, history, gr.update(value=''), "历史记录不存在"
    
    return chatbot, history, gr.update(value=item['natural_language']), f"已加载历史记录: {item['natural_language'][:30]}..."


def toggle_favorite_for_history(selection):
    history_id = parse_history_id_from_selection(selection)
    if not history_id:
        return "请选择有效的历史记录", refresh_history_list(), refresh_favorites_list()
    
    new_status = history_db.toggle_favorite(history_id)
    if new_status is None:
        return "历史记录不存在", refresh_history_list(), refresh_favorites_list()
    
    if new_status:
        return "已添加到收藏", refresh_history_list(), refresh_favorites_list()
    else:
        return "已取消收藏", refresh_history_list(), refresh_favorites_list()


def delete_history_item(selection):
    history_id = parse_history_id_from_selection(selection)
    if not history_id:
        return "请选择有效的历史记录", refresh_history_list(), refresh_favorites_list()
    
    success = history_db.delete_history(history_id)
    if success:
        return "已删除历史记录", refresh_history_list(), refresh_favorites_list()
    else:
        return "删除失败", refresh_history_list(), refresh_favorites_list()


def clear_all_history():
    count = history_db.clear_all_history()
    return f"已清除 {count} 条历史记录", refresh_history_list(), refresh_favorites_list()


def search_history(keyword):
    if not keyword or keyword.strip() == "":
        return refresh_history_list(), "请输入搜索关键词"
    
    results = history_db.search_history(keyword.strip(), limit=50)
    if results:
        choices = [format_history_item(item) for item in results]
        return gr.update(choices=choices, value=None), f"找到 {len(results)} 条相关记录"
    else:
        return gr.update(choices=["未找到相关记录"], value=None), "未找到相关记录"


with gr.Blocks(title="ChatSQL-GLM") as demo:
    gr.HTML("""<h1 align="center">🤖ChatSQL-GLM</h1>""")
    
    with gr.Row():
        with gr.Column(scale=1, min_width=300):
            with gr.Tabs():
                with gr.TabItem("历史记录"):
                    history_list = gr.Radio(
                        choices=get_history_list(),
                        label="查询历史记录",
                        info="点击选择可复用，支持搜索和收藏",
                        interactive=True
                    )
                    search_input = gr.Textbox(
                        label="搜索历史",
                        placeholder="输入关键词搜索...",
                        lines=1
                    )
                    with gr.Row():
                        search_btn = gr.Button("搜索", variant="secondary")
                        refresh_btn = gr.Button("刷新", variant="secondary")
                    
                    with gr.Row():
                        reuse_btn = gr.Button("复用查询", variant="primary")
                        favorite_btn = gr.Button("收藏/取消", variant="secondary")
                    
                    with gr.Row():
                        delete_btn = gr.Button("删除选中", variant="secondary")
                        clear_all_btn = gr.Button("清空历史", variant="stop")
                    
                    history_status = gr.Textbox(
                        label="状态",
                        interactive=False,
                        lines=2
                    )
                
                with gr.TabItem("收藏夹"):
                    favorites_list = gr.Radio(
                        choices=get_favorites_list(),
                        label="收藏的查询",
                        info="已收藏的SQL查询，可快速复用",
                        interactive=True
                    )
                    with gr.Row():
                        reuse_favorite_btn = gr.Button("复用收藏", variant="primary")
                        refresh_favorites_btn = gr.Button("刷新", variant="secondary")
                    
                    favorites_status = gr.Textbox(
                        label="状态",
                        interactive=False,
                        lines=2
                    )
        
        with gr.Column(scale=4):
            chatbot = gr.Chatbot(height=600)
            with gr.Row():
                with gr.Column(scale=4):
                    with gr.Column(scale=12):
                        user_input = gr.Textbox(show_label=False, placeholder="Input...", lines=10).style(
                            container=False)
                    with gr.Column(min_width=32, scale=1):
                        submitBtn = gr.Button("Submit", variant="primary")
                with gr.Column(scale=1):
                    emptyBtn = gr.Button("Clear History")
                    # max_length = gr.Slider(0, 4096, value=2048, step=1.0, label="Maximum length", interactive=True)
                    # top_p = gr.Slider(0, 1, value=0.7, step=0.01, label="Top P", interactive=True)
                    # temperature = gr.Slider(0, 1, value=0.95, step=0.01, label="Temperature", interactive=True)

    history = gr.State([])

    submitBtn.click(predict, [user_input, chatbot, history], [chatbot, history, history_list, favorites_list],
                    show_progress=True)
    submitBtn.click(reset_user_input, [], [user_input])

    emptyBtn.click(reset_state, outputs=[chatbot, history], show_progress=True)
    
    refresh_btn.click(refresh_history_list, outputs=[history_list])
    refresh_favorites_btn.click(refresh_favorites_list, outputs=[favorites_list])
    
    search_btn.click(search_history, [search_input], [history_list, history_status])
    
    reuse_btn.click(reuse_history_item, [history_list, chatbot, history], [chatbot, history, user_input, history_status])
    reuse_favorite_btn.click(reuse_history_item, [favorites_list, chatbot, history], [chatbot, history, user_input, favorites_status])
    
    favorite_btn.click(toggle_favorite_for_history, [history_list], [history_status, history_list, favorites_list])
    
    delete_btn.click(delete_history_item, [history_list], [history_status, history_list, favorites_list])
    clear_all_btn.click(clear_all_history, outputs=[history_status, history_list, favorites_list])

demo.queue().launch(share=False, inbrowser=True)
