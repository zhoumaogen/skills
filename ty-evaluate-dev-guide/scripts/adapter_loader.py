# -*- coding: utf-8 -*-
"""按冻结计划，从当前技能的安装目录加载宿主适配器。"""
import importlib.util
import re
from functools import lru_cache
from pathlib import Path


def require(ok, message):
    if not ok:
        raise ValueError(message)


def adapter_for(plan):
    name = plan.get('agent', 'codex')
    require(isinstance(name, str) and re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name),
            'agent 须使用小写字母、数字和连字符')
    log_format = plan.get('log_format', name)
    require(isinstance(log_format, str) and re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', log_format),
            'log_format 须使用小写字母、数字和连字符')
    return _load(log_format)


@lru_cache(maxsize=None)
def _load(name):
    agents = Path(__file__).resolve().parents[1] / 'agents'
    path = (agents / name / 'adapter.py').resolve()
    require(path.is_relative_to(agents) and path.is_file(),
            f'未找到已安装的 {name} 适配器。请用 log_format 选择兼容的已有解析器，格式不兼容时再补充解析')
    spec = importlib.util.spec_from_file_location(f'dev_guide_{name}', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for method in ('check_ready', 'events', 'check_model', 'last_reply', 'measure', 'tool_output'):
        require(callable(getattr(module, method, None)), f'agents/{name}/adapter.py 缺少 {method} 函数')
    return module
