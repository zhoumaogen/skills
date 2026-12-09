# -*- coding: utf-8 -*-
"""反馈或清理前，按聊天和 Git 基线封存一次交付。"""
import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from adapter_loader import adapter_for
from evidence import business_rows, digest, load_plan, read_json, require, session_plan, write_json


def capture(args):
    root = args.round_dir.resolve()
    plan = load_plan(root, archived=True)
    key = f'{args.task}.{args.repeat}.{args.group}'
    require(any(t['id'] == args.task for t in plan['tasks']), '任务未登记')
    start = root/'preflight'/key
    state = read_json(start/'state.json')
    require((state['task'], state['repeat'], state['group']) == (args.task, args.repeat, args.group), '开场证据错配')
    require(digest((root/'plan.json').read_bytes()) == state['plan_sha256'], '预登记已变化')
    parent = root/'captures'/key
    dest = parent/args.stage
    require(not dest.exists(), '该次快照已经存在。保留首次交付，使用新的阶段名')
    raw = args.log.read_bytes()
    if args.stage == 'attempt2':
        require(not (parent/'final').exists(), '最终交付已封存')
    if args.stage != 'first':
        previous_stage = 'attempt2' if args.stage == 'final' and (parent/'attempt2').exists() else 'first'
        receipt = parent/previous_stage/'receipt.json'
        require(receipt.is_file(), '应先封存前一次交付')
        previous = (receipt.parent/'session.jsonl').read_bytes()
        require(digest(previous) == read_json(receipt)['files']['session.jsonl']
                and len(raw) > len(previous) and raw.startswith(previous), '当前日志须延续前一次交付')
    before = (start/'session.jsonl').read_bytes()
    context = session_plan(plan, state, before)
    adapter = adapter_for(plan)
    rows = business_rows(adapter, raw, before, context)
    expected = {k for k,v in state['resources'].items() if 'branch' in v}
    repos = {}
    for arg in args.repo:
        name, _, path = arg.partition('=')
        wt = Path(path).resolve(strict=True)
        require(name in expected and name not in repos and digest(str(wt).encode('utf8')) ==
                state['resources'][name]['path_id'], '仓库与开场不一致')
        repos[name] = wt
    require(set(repos) == expected, '应覆盖所有代码工作树')
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        folder = Path(tmp)/'stage'
        folder.mkdir()
        (folder/'session.jsonl').write_bytes(raw)
        reply_line = None
        reply = adapter.last_reply(rows)
        if reply is not None:
            reply_line, reply_text = reply
            (folder/'reply.md').write_text(reply_text, encoding='utf8')
        for name, wt in repos.items():
            wd = folder/'git'/name
            wd.mkdir(parents=True)
            def git(*cmd):
                return subprocess.check_output(['git','-C',str(wt),*cmd])
            (wd/'head.txt').write_bytes(git('rev-parse','HEAD'))
            (wd/'status.txt').write_bytes(git('status','--porcelain=v1','--untracked-files=all'))
            (wd/'changes.patch').write_bytes(git('diff','--binary',state['resources'][name]['version']))
            for rel in git('ls-files','--others','--exclude-standard','-z').decode('utf8').split('\0'):
                if rel:
                    src = (wt/rel).resolve(strict=True)
                    require(src.is_relative_to(wt) and src.is_file(), '未跟踪文件超出检出目录或类型异常')
                    dst = wd/'untracked'/rel
                    dst.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(src,dst)
        for arg in args.artifact:
            name, sep, path = arg.partition('=')
            require(sep and name not in ('','.','..') and '/' not in name and '\\' not in name and ':' not in name,
                    '额外交付物应使用单个安全文件名')
            dst = folder/'artifacts'/name
            require(not dst.exists(), '交付物文件名重复')
            dst.parent.mkdir(exist_ok=True)
            shutil.copyfile(Path(path).resolve(strict=True), dst)
        hashes = {p.relative_to(folder).as_posix(): digest(p.read_bytes())
                  for p in sorted(folder.rglob('*')) if p.is_file()}
        write_json(folder/'receipt.json',dict(agent=plan.get('agent', 'codex'), chat=state['chat'],
                                              phase=args.stage, reply_line=reply_line, files=hashes))
        folder.rename(dest)
    print(dest)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description='在评估目录封存原生会话、两阶段答复、全部仓库差异及额外交付物。')
    cli.add_argument('round_dir', type=Path)
    cli.add_argument('task')
    cli.add_argument('group', choices=['A','B'])
    cli.add_argument('stage', choices=['first','attempt2','final'])
    cli.add_argument('--repeat', type=int, default=1)
    cli.add_argument('--log', type=Path, required=True)
    cli.add_argument('--repo', action='append', default=[], metavar='名称=工作树')
    cli.add_argument('--artifact', action='append', default=[], metavar='文件名=交付文件')
    try:
        capture(cli.parse_args())
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        cli.exit(2, f'封存失败：{exc}\n')
