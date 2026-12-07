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

  python3 tools/reports.py context <任务> [--date YYYY-MM-DD] [--part N]
      一次输出某个任务开始时需要读的全部内容（分部分输出，规则同 digest）：
      巡检（夜盘巡检、盘中巡检、收盘巡检都写“巡检”）：上一份每日报告全文（本次指令的起点），
          最新周复盘的“下周参考”整节（含 6.0 下周起始有效指令），最新月复盘的“下月参考”，最新年复盘的“明年参考”。
      夜间复盘：上一份夜间复盘全文（日期早于 --date），--date 当天的全部巡检全文，以及上面三项参考。
      周复盘：--date 写该周周五（或最后一个交易日）。上一份周复盘的“下周参考”，该周周一到 --date 的 digest，
          以及最新月复盘、年复盘的参考。
      --date 不写时用伦敦时间的今天。

  类型：巡检（含夜盘、盘中、收盘巡检）、夜盘巡检、盘中巡检、收盘巡检、夜间复盘、日报（巡检或夜间复盘）、
        周复盘、月复盘、年复盘
  日期可写 YYYY-MM-DD、YYYY-MM 或 YYYY；只写一个日期时，表示那一天、那个月或那一年。

会搜索整个仓库（包括 YYYY-MM/ 和 YYYY/ 归档文件夹），按文件名里的日期排序，
忽略路径中带“测试”的文件。
"""
import os
import re
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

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

# 各类复盘里供后续任务参考的小节（按标题关键词识别）
REF_SECTIONS = (('周复盘', '下周参考'), ('月复盘', '下月参考'), ('年复盘', '明年参考'))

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


def read_report(r):
    with open(os.path.join(ROOT, r['path']), encoding='utf-8') as f:
        return f.read().strip() + '\n'


def section(text, keyword):
    """标题含 keyword 的那个 ## 小节（连同其中的 ### 子节）；找不到时返回 None。"""
    for p in re.split(r'(?m)^(?=## )', text)[1:]:
        if keyword in p.splitlines()[0]:
            return p.strip() + '\n'
    return None


def digest_blocks(reports, lo, hi):
    blocks = []
    first_daily = True
    for r in reports:
        if not (kind_ok(r, None) and in_range(r, lo, hi)):
            continue
        text = read_report(r)
        dropped = []
        if r['kind'] in DAILY_KINDS:
            if not first_daily:
                text, dropped = drop_sections(text, DROP_SECTIONS[r['kind']])
            first_daily = False
        note = '（已省略：%s）' % '；'.join(dropped) if dropped else '（全文）'
        blocks.append('===== %s %s =====\n%s' % (r['path'], note, text))
    return blocks


def print_parts(blocks, part, title):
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
    print('##### %s 第 %d 部分，共 %d 部分（%d 段）#####\n' % (title, part, total, len(blocks)))
    print(parts[part - 1].rstrip())
    if part < total:
        print('\n##### 还有后续内容：继续运行同一条命令并加上 --part %d #####' % (part + 1))
    else:
        print('\n##### 已是最后一部分 #####')


def pop_option(args, name, convert=str):
    if name not in args:
        return args, None
    i = args.index(name)
    try:
        value = convert(args[i + 1])
    except (IndexError, ValueError):
        fail('%s 后面的值不对' % name)
    return args[:i] + args[i + 2:], value


def cmd_digest(args):
    args, part = pop_option(args, '--part', int)
    lo, hi, kind = parse_range(args)
    if kind is not None:
        fail('digest 不接受类型参数')
    print_parts(digest_blocks(scan(), lo, hi), part or 1, 'digest')


def reference_blocks(reports, skip_weekly=False):
    blocks = []
    for kind, keyword in REF_SECTIONS:
        if skip_weekly and kind == '周复盘':
            continue
        found = [r for r in reports if r['kind'] == kind]
        if not found:
            blocks.append('===== 参考：还没有%s =====\n' % kind)
            continue
        text = read_report(found[-1])
        sec = section(text, keyword)
        if sec:
            blocks.append('===== 参考：最新%s %s 的“%s”整节 =====\n%s' % (kind, found[-1]['path'], keyword, sec))
        else:
            blocks.append('===== 参考：最新%s %s（没有找到“%s”小节，输出全文）=====\n%s' % (
                kind, found[-1]['path'], keyword, text))
    return blocks


def cmd_context(args):
    args, part = pop_option(args, '--part', int)
    args, date = pop_option(args, '--date')
    if len(args) != 1:
        fail('context 需要一个任务名')
    task = args[0]
    today = parse_date(date, False) if date else datetime.now(ZoneInfo('Europe/London')).strftime('%Y-%m-%d')
    reports = scan()
    blocks = []
    if task in ('巡检',) + INSPECTIONS:
        daily = [r for r in reports if r['kind'] in DAILY_KINDS]
        if daily:
            blocks.append('===== 上一份报告（本次指令的起点）%s（全文）=====\n%s' % (daily[-1]['path'], read_report(daily[-1])))
        else:
            blocks.append('===== 没有找到上一份每日报告 =====\n')
        weekly = [r for r in reports if r['kind'] == '周复盘']
        if daily and weekly and reports.index(weekly[-1]) > reports.index(daily[-1]):
            blocks.append('===== 注意：最新周复盘 %s 写于上一份报告之后，它的“下周起始有效指令”（6.0）是本次的起点 =====\n'
                          % weekly[-1]['path'])
        blocks += reference_blocks(reports)
    elif task == '夜间复盘':
        prev = [r for r in reports if r['kind'] == '夜间复盘' and r['date'] < today]
        if prev:
            blocks.append('===== 上一份夜间复盘 %s（全文）=====\n%s' % (prev[-1]['path'], read_report(prev[-1])))
        else:
            blocks.append('===== 没有找到上一份夜间复盘 =====\n')
        todays = [r for r in reports if r['kind'] in INSPECTIONS and r['date'] == today]
        for r in todays:
            blocks.append('===== 今天（%s）的巡检 %s（全文）=====\n%s' % (today, r['path'], read_report(r)))
        if not todays:
            blocks.append('===== 今天（%s）没有巡检报告存档 =====\n' % today)
        blocks += reference_blocks(reports)
    elif task == '周复盘':
        friday = datetime.strptime(today, '%Y-%m-%d')
        monday = (friday - timedelta(days=friday.weekday())).strftime('%Y-%m-%d')
        prev = [r for r in reports if r['kind'] == '周复盘' and r['date'] < monday]
        if prev:
            text = read_report(prev[-1])
            sec = section(text, '下周参考') or text
            blocks.append('===== 上一份周复盘 %s 的“下周参考”（检查本周是否兑现）=====\n%s' % (prev[-1]['path'], sec))
        else:
            blocks.append('===== 没有找到上一份周复盘 =====\n')
        week = digest_blocks(reports, monday, today)
        blocks += week or ['===== 本周（%s 至 %s）没有每日报告 =====\n' % (monday, today)]
        blocks += reference_blocks(reports, skip_weekly=True)
    else:
        fail('context 的任务名应为：巡检、夜盘巡检、盘中巡检、收盘巡检、夜间复盘或周复盘')
    print_parts(blocks, part or 1, 'context %s' % task)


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
    elif cmd == 'context':
        cmd_context(args)
    else:
        fail('未知命令：%s' % cmd)


if __name__ == '__main__':
    try:
        main()
    except BrokenPipeError:
        # 输出被截断（例如接了 | head）不算错误
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
