# -*- coding: utf-8 -*-
"""API 入力スキーマ（Pydantic）。

範囲外の値（巨大な ctx・予算・長すぎる本文など）はここで弾き、
VRAM 枯渇や文脈溢れを入口で防ぐ。allow_cloud の既定は False で、
外部送信は明示許可がある場合のみ。
"""
from typing import Literal
from pydantic import BaseModel, Field


# 推論ポリシー（思考・生成予算・文脈上限）の入力スキーマ。
class Policy(BaseModel):
    thinking: bool|None=None
    thinking_budget: int|None=Field(default=None,ge=0,le=32768)
    answer_budget: int|None=Field(default=None,ge=1,le=32768)
    num_ctx: int|None=Field(default=None,ge=1024,le=131072)
    auto_retry: bool=True
    temperature: float|None=Field(default=None,ge=0,le=2)
    allow_cloud: bool=False
    include_project_context: bool=False


class DevelopmentConnection(BaseModel):
    method: Literal['none', 'local', 'ssh', 'agent']
    target: str | None = Field(default=None, max_length=128)


# チャット要求の入力スキーマ。
class Chat(BaseModel):
    chat_id:str
    text:str=Field(min_length=1,max_length=30000)
    mode:str='auto'
    reasoning_effort:str|None=None
    localai:Policy=Field(default_factory=Policy)
    attachment_ids:list[str]=Field(default_factory=list,max_length=8)
    development_connection: DevelopmentConnection | None = None
    # 送った質問を直すとき、その質問の番号（§119）。
    edit_message_id: int | None = Field(default=None, ge=1)
    # 回答の途中で言葉を足すとき、区切る回答の番号（§132）。
    interrupt_run_id: str | None = Field(default=None, max_length=64)


class Project(BaseModel):
    name:str=Field(min_length=1,max_length=100)
    rules:str=Field(default='',max_length=8000)
class Rules(BaseModel):
    rules:str=Field(max_length=8000)
class ChatUpdate(BaseModel):
    title:str=Field(min_length=1,max_length=200)
    project_id:str|None=None
class Links(BaseModel):
    source_ids:list[str]=Field(max_length=10)


class ExternalMessage(BaseModel):
    role:str
    content:str=Field(max_length=30000)
# 補完要求の入力スキーマ。
class Completion(BaseModel):
    model:str='auto'
    messages:list[ExternalMessage]=Field(min_length=1,max_length=100)
    stream:bool=False
    chat_id:str|None=None
    attachment_ids:list[str]=Field(default_factory=list,max_length=8)
    persist:bool=False
    reasoning_effort:str|None=None
    localai:Policy=Field(default_factory=Policy)
    max_tokens:int|None=Field(default=None,ge=1,le=32768)
    max_completion_tokens:int|None=Field(default=None,ge=1,le=32768)


class PdfPage(BaseModel):
    page:int=Field(ge=1,le=10000)


class IdeSettings(BaseModel):
    record:bool=False
