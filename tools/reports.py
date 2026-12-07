#!/usr/bin/env python3
"""
T212 报告查找与汇总脚本（云端定时任务使用；不联网，只读文件，不修改任何东西）。

用法（在任何目录运行都可以，输出的路径相对于仓库根目录）：

  python3 tools/reports.py latest <类型> [--before YYYY-MM-DD]
      输出某类报告中，文件名日期最新的一份的路径。
      --before 只看日期早于该日的报告（不含当天）。

  python3 tools/reports.py list <起> [<止>] [类型]
      按时间顺序列出日期在 [起, 止] 内的报告路径。不写类型时列出每日报告和周复盘。

  python3 tools/reports.py digest <起> [<止>] [--part N]
      按时间顺序输出这段日期内的每日报告和周复盘正文，供月度复盘阅读：
      周复盘、夜间复盘输出全文（夜间复盘只省略“今日复盘一课”）；
      巡检输出第 1、2、4 节（最高指令、操作与挂单核对表、涨跌结论与决策依据），
      省略第 3 节实时状态表和第 5 节微课堂；这段日期内的第一份每日报告输出全文。
      内容较多时分成几部分输出，每部分开头写明“第 N 部分，共 M 部分”，用 --part 读后面的部分。

  类型：巡检（含夜盘、盘中、收盘巡检）、夜盘巡检、盘中巡检、收盘巡检、夜间复盘、日报（巡检或夜间复盘）、
        周复盘、月复盘、年复盘
  日期可写 YYYY-MM-DD、YYYY-MM 或 YYYY；只写一个日期时，表示那一天、那个月或那一年。

会搜索整个仓库（包括 YYYY-MM/ 和 YYYY/ 归档文件夹），按文件名里的日期排序，
忽略路径中带“测试”的文件。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PART_CHARS = 24000

INSPECTIONS = ('夜盘巡检', '盘中巡检', '收盘巡检')
DAILY_KINDS = INSPECTIONS + ('夜间复盘',)
ALL_KINDS = DAILY_KINDS + ('巡检', '日报', '周复盘', '月复盘', '年复盘')

DAY_DIR = re.compile(r'^\d{4}-\d{2}-\d{2}$')
DAILY_FILE = re.compile(r'^(\d{4})-(夜盘巡检|盘中巡检|收盘巡检|夜间复盘)\.md$')
PERIOD_FILES = (
    ('周复盘', re.compile(r'^(\d{4}-\d{2}-\d{2})-周复盘(?:-(\d{4}))?\.md$')),
    ('月复盘', re.compile(r'^(\d{4}-\d{2})-月复盘(?:-(\d{4}))?\.md$')),
    ('年复盘', re.compile(r'^(\d{4})-年复盘(?:-(\d{4}))?\.md$')),
)
# 同一天里的先后顺序：每日报告，然后周复盘，然后月复盘、年复盘
KIND_ORDER = dict({k: 0 for k in DAILY_KINDS}, 周复盘=1, 月复盘=2, 年复盘=3)

# digest 里省略的小节（按标题关键词识别）
DROP_SECTIONS = dict({k: ('实盘持仓与重点候选股', '微课堂') for k in INSPECTIONS}, 夜间复盘=('一课',))


def fail(msg):
    sys.stderr.write(msg + '\n\n' + __doc__)
    sys.exit(2)


def scan():
    reports = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith('.') and not (dirpath == ROOT and d == 'tools')
        )
        for name in filenames:
            if not name.endswith('.md'):
                continue
            rel = os.path.relpath(os.path.join(dirpath, name), ROOT).replace(os.sep, '/')
            if '测试' in rel:
                continue
            parent = os.path.basename(dirpath)
            m = DAILY_FILE.match(name)
            if m and DAY_DIR.match(parent):
                reports.append({'path': rel, 'kind': m.group(2), 'date': parent, 'time': m.group(1)})
                continue
            for kind, rx in PERIOD_FILES:
                m = rx.match(name)
                if m:
                    reports.append({'path': rel, 'kind': kind, 'date': m.group(1), 'time': m.group(2) or ''})
                    break
    reports.sort(key=lambda r: (r['date'], KIND_ORDER[r['kind']], r['time'], r['path']))
    return reports


def kind_ok(r, kind):
    if kind is None:
        return r['kind'] in DAILY_KINDS or r['kind'] == '周复盘'
    if kind == '日报':
        return r['kind'] in DAILY_KINDS
    if kind == '巡检':
        return r['kind'] in INSPECTIONS
    return r['kind'] == kind


def parse_date(s, end):
    if re.match(r'^\d{4}-\d{2}-\d{2}$', s):
        return s
    if re.match(r'^\d{4}-\d{2}$', s):
        return s + ('-31' if end else '-01')
    if re.match(r'^\d{4}$', s):
        return s + ('-12-31' if end else '-01-01')
    fail('日期格式不对：%s（应为 YYYY-MM-DD、YYYY-MM 或 YYYY）' % s)


def in_range(r, lo, hi):
    n = len(r['date'])
    return lo[:n] <= r['date'] <= hi[:n]


def parse_range(args):
    """args: [起, (止), (类型)] -> lo, hi, kind"""
    kind = None
    if args and args[-1] in ALL_KINDS:
        kind = args[-1]
        args = args[:-1]
    if len(args) == 1:
        return parse_date(args[0], False), parse_date(args[0], True), kind
    if len(args) == 2:
        return parse_date(args[0], False), parse_date(args[1], True), kind
    fail('需要 1 个或 2 个日期')


def drop_sections(text, keywords):
    parts = re.split(r'(?m)^(?=## )', text)
    kept, dropped = [parts[0]], []
    for p in parts[1:]:
        heading = p.splitlines()[0][3:].strip()
        if any(k in heading for k in keywords):
            dropped.append(heading)
        else:
            kept.append(p)
    return ''.join(kept), dropped


def cmd_latest(args):
    before = None
    if '--before' in args:
        i = args.index('--before')
        if i + 1 >= len(args):
            fail('--before 后面要写日期')
        before = parse_date(args[i + 1], False)
        args = args[:i] + args[i + 2:]
    if len(args) != 1 or args[0] not in ALL_KINDS:
        fail('latest 需要一个类型')
    kind = args[0]
    found = [r for r in scan() if kind_ok(r, kind)
             and (before is None or r['date'] < before[:len(r['date'])])]
    print(found[-1]['path'] if found else '（没有找到符合条件的报告）')


def cmd_list(args):
    lo, hi, kind = parse_range(args)
    found = [r for r in scan() if kind_ok(r, kind) and in_range(r, lo, hi)]
    print('\n'.join(r['path'] for r in found) if found else '（没有找到符合条件的报告）')


def cmd_digest(args):
    part = 1
    if '--part' in args:
        i = args.index('--part')
        try:
            part = int(args[i + 1])
        except (IndexError, ValueError):
            fail('--part 后面要写数字')
        args = args[:i] + args[i + 2:]
    lo, hi, kind = parse_range(args)
    if kind is not None:
        fail('digest 不接受类型参数')
    blocks = []
    first_daily = True
    for r in scan():
        if not (kind_ok(r, None) and in_range(r, lo, hi)):
            continue
        with open(os.path.join(ROOT, r['path']), encoding='utf-8') as f:
            text = f.read().strip() + '\n'
        dropped = []
        if r['kind'] in DAILY_KINDS:
            if not first_daily:
                text, dropped = drop_sections(text, DROP_SECTIONS[r['kind']])
            first_daily = False
        note = '（已省略：%s）' % '；'.join(dropped) if dropped else '（全文）'
        blocks.append('===== %s %s =====\n%s' % (r['path'], note, text))
    if not blocks:
        print('（没有找到符合条件的报告）')
        return
    # 按报告边界分部分；单份报告超长时独占一部分
    parts, cur = [], ''
    for b in blocks:
        if cur and len(cur) + len(b) > PART_CHARS:
            parts.append(cur)
            cur = ''
        cur += b + '\n'
    parts.append(cur)
    if not 1 <= part <= len(parts):
        fail('只有 %d 部分' % len(parts))
    total = len(parts)
    print('##### digest 第 %d 部分，共 %d 部分（%d 份报告）#####\n' % (part, total, len(blocks)))
    print(parts[part - 1].rstrip())
    if part < total:
        print('\n##### 还有后续内容：继续运行同一条命令并加上 --part %d #####' % (part + 1))
    else:
        print('\n##### 已是最后一部分 #####')


def main():
    if len(sys.argv) < 2:
        fail('缺少命令')
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == 'latest':
        cmd_latest(args)
    elif cmd == 'list':
        cmd_list(args)
    elif cmd == 'digest':
        cmd_digest(args)
    else:
        fail('未知命令：%s' % cmd)


if __name__ == '__main__':
    try:
        main()
    except BrokenPipeError:
        # 输出被截断（例如接了 | head）不算错误
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
