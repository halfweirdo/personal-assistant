#!/usr/bin/env python3
"""个人助手统一校验入口（只读，不修改文件）。

用法：
  /usr/bin/python3 系统维护/脚本/check.py md
  /usr/bin/python3 系统维护/脚本/check.py memory
  /usr/bin/python3 系统维护/脚本/check.py project
  /usr/bin/python3 系统维护/脚本/check.py skill
  /usr/bin/python3 系统维护/脚本/check.py handoff
  /usr/bin/python3 系统维护/脚本/check.py links
  /usr/bin/python3 系统维护/脚本/check.py report

运行环境：
  - 固定使用同一个 Python 解释器；当前实测 /usr/bin/python3（3.9.6）。
  - 需要 PyYAML；缺失时直接失败，不自动安装、不切换解释器。
  - Jieba、SQLite/FTS5 只在索引维护和检索验收时使用，本脚本不依赖。

发现问题时退出码为 1；缺少依赖时退出码为 2。
"""

import datetime
import os
import re
import sys
import urllib.parse
from collections import Counter

try:
    import yaml
except ImportError:
    print("缺少 PyYAML：请用固定解释器安装后再运行；脚本不会自动安装或切换解释器。")
    sys.exit(2)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKIP_DIRS = {".git", ".obsidian", ".workbuddy", ".mobai-scratch", ".echoink",
             ".claudian", ".hilighter", ".screenshots", ".smtcmp_json_db"}
ACTIVE_DIRS = ("系统", "用户", "项目", "知识库", "任务", "模板", "技能库")
HISTORY_DIR = "系统维护/运行记录"
READONLY_DIRS = ("输入资料",)
READONLY_FILES = ()
TEMPLATE_DIR = "模板"
FORMAL_TOP_DIRS = {"系统", "用户", "项目", "知识库", "输入资料", "任务", "技能库", "系统维护", "模板"}
RUNTIME_TOP_DIRS = {".git", ".obsidian", ".workbuddy", ".mobai-scratch", ".echoink",
                    ".claudian", ".hilighter", ".screenshots", ".smtcmp_json_db", "EchoInk"}
ROOT_FILES = {"AGENTS.md", "启动说明.md", "工作台.md"}

PROJECT_STATES = {"进行中", "等待外部", "已结项", "归档"}
HANDOFF_STATES = {"进行中", "暂停", "等待确认", "已完成"}

OWNER_TYPES = {"用户", "项目", "助手"}
CONTENT_TYPES = {"事实", "偏好", "习惯与倾向", "目标", "决策", "经历与经验", "纠正记录"}
SAVE_LEVELS = {"核心记忆", "普通长期记忆"}
DATA_LEVELS = {"L1", "L2", "L3"}
SCOPE_TYPES = {"全局", "指定项目", "指定任务"}
NATURES = {"用户明确表达", "用户确认", "直接观察", "外部资料", "助手归纳", "模型推断"}
VERIFY_CONCLUSIONS = {"待核验", "已核实", "存在争议", "不可核验"}
VERIFY_METHODS = {"用户确认", "单一来源核对", "多来源相互印证"}
VALIDITY_STATES = {"当前有效", "已失效", "未知", "不适用"}
MGMT_STATES = {"正常", "已撤回", "已替代", "已归档", "已隔离"}
SOURCE_ACCESS_STATES = {"正常", "暂时无法访问", "权限不足", "已确认删除/失效"}
RELATION_TARGETS = {
    "关联项目": "项目",
    "关联任务": "任务",
    "关联记忆": "记忆",
    "补充": "记忆",
    "支持": "记忆",
    "冲突": "记忆",
    "纠正": "记忆",
    "关联知识": "知识",
}
SKILL_STATES = {"候选", "待审核", "已启用", "待修订", "已停用", "已废弃"}
LEGACY_SKILL_STATES = {"候选", "启用", "停用"}

DATE_KEYS = ("创建", "更新", "开始", "目标完成", "复核日期", "决定日期", "定稿日期", "归档")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$")
FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n", re.S)
WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
MDLINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\n]+)\)")
FENCED_CODE_RE = re.compile(r"```.*?```", re.S)
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")


def rel(path):
    return os.path.relpath(path, ROOT).replace(os.sep, "/")


def is_template(path):
    return rel(path).startswith(TEMPLATE_DIR + "/")


def iter_md(subdirs=None, skip_history=True, skip_readonly=True):
    for dirpath, dirnames, filenames in os.walk(ROOT):
        rdir = rel(dirpath)
        if rdir == ".":
            rdir = ""
        parts = rdir.split("/") if rdir else []
        if any(p in SKIP_DIRS for p in parts):
            dirnames[:] = []
            continue
        # 嵌套的独立 Git 仓库由它自己的规则管理，不按本库 Markdown 规则检查。
        if rdir and os.path.exists(os.path.join(dirpath, ".git")):
            dirnames[:] = []
            continue
        if subdirs and not any(rdir == d or rdir.startswith(d + "/") for d in subdirs):
            continue
        if skip_history and rdir.startswith(HISTORY_DIR):
            continue
        if skip_readonly and any(rdir == d or rdir.startswith(d + "/") for d in READONLY_DIRS):
            continue
        for name in filenames:
            if name.endswith(".md"):
                full = os.path.join(dirpath, name)
                if skip_readonly and rel(full) in READONLY_FILES:
                    continue
                yield full


def parse_front(path):
    text = open(path, encoding="utf-8", errors="replace").read()
    m = FRONTMATTER_RE.match(text)
    if not m:
        return None, text, "缺少 YAML frontmatter"
    raw = m.group(1)
    keys = [line.split(":", 1)[0].strip() for line in raw.splitlines()
            if line and not line.startswith((" ", "-", "#")) and ":" in line]
    dup = [k for k, n in Counter(keys).items() if n > 1]
    try:
        data = yaml.safe_load(raw) or {}
    except yaml.YAMLError as e:
        return None, text, "YAML 解析失败：%s" % e
    if not isinstance(data, dict):
        return None, text, "frontmatter 不是键值结构"
    if dup:
        return data, text, "重复键：%s" % ", ".join(dup)
    return data, text, None


def as_text(value):
    if value is None:
        return ""
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()[:10]
    return str(value).strip()


def is_real_date(value):
    text = as_text(value)
    if not DATE_RE.match(text):
        return False
    try:
        datetime.date.fromisoformat(text)
        return True
    except ValueError:
        return False


def check_date_field(path, key, value, errors):
    if value is None or as_text(value) == "":
        return
    text = as_text(value)
    if is_template(path) and ("YYYY" in text or "MM" in text or "DD" in text):
        return
    if not is_real_date(text):
        errors.append("%s：%s 不是有效日期 YYYY-MM-DD（当前：%s）" % (rel(path), key, text))


def check_enum(value, allowed, path, key, errors):
    text = as_text(value)
    if text and text not in allowed:
        errors.append("%s：%s 的值 %s 不在允许范围内（%s）" % (
            rel(path), key, text, "、".join(sorted(allowed))))


def check_list_of_dicts(value, path, key, errors):
    if value is None:
        return []
    if not isinstance(value, list):
        errors.append("%s：%s 应为列表" % (rel(path), key))
        return []
    result = []
    for i, item in enumerate(value, 1):
        if not isinstance(item, dict):
            errors.append("%s：%s 第 %d 项不是键值结构" % (rel(path), key, i))
            continue
        result.append((i, item))
    return result


def check_md():
    errors, warnings, total = [], [], 0
    for path in iter_md(ACTIVE_DIRS, skip_history=True, skip_readonly=True):
        total += 1
        data, _, err = parse_front(path)
        if err:
            if data is None:
                warnings.append("%s：%s" % (rel(path), err))
            else:
                errors.append("%s：%s" % (rel(path), err))
            continue
        if (not data.get("类型") and not data.get("记录编号")
                and os.path.basename(path) != "SKILL.md"):
            warnings.append("%s：缺少 类型 字段" % rel(path))
        # 旧格式用户记录保留只读兼容，不按新日期规则阻断。
        legacy_record = (rel(path).startswith(("用户/记忆/", "用户/决策/"))
                         and not data.get("记录编号"))
        if not legacy_record:
            for key in DATE_KEYS:
                if key in data:
                    check_date_field(path, key, data.get(key), errors)
    return errors, warnings, "检查文件 %d 个" % total


def check_memory():
    errors, warnings, total = [], [], 0
    seen_ids = {}
    for path in iter_md(("用户/记忆", "用户/决策"), skip_history=True, skip_readonly=True):
        total += 1
        data, _, err = parse_front(path)
        if err:
            errors.append("%s：%s" % (rel(path), err))
            continue

        record_id = as_text(data.get("记录编号"))
        if not record_id:
            # 旧格式记录：保留只读兼容，不按新结构阻断。
            missing = [k for k in ("编号", "状态", "来源", "适用范围") if not data.get(k)]
            if missing:
                warnings.append("%s：旧格式记录缺少 %s；按兼容规则保留，不阻断" % (
                    rel(path), "、".join(missing)))
            else:
                warnings.append("%s：旧格式记录（无 记录编号）；修改时按新结构迁移" % rel(path))
            continue

        if not UUID_RE.match(record_id):
            errors.append("%s：记录编号不是 UUIDv4" % rel(path))
        if record_id in seen_ids:
            errors.append("%s：记录编号与 %s 重复" % (rel(path), seen_ids[record_id]))
        else:
            seen_ids[record_id] = rel(path)

        required = (
            "记录编号", "数据结构版本", "记录修订号", "主要归属类型",
            "主要内容类型", "保存层级", "数据等级", "适用范围类型",
            "信息性质", "核验结论", "信息有效状态", "来源",
            "创建日期", "更新日期",
        )
        for key in required:
            if data.get(key) is None or as_text(data.get(key)) == "":
                errors.append("%s：缺少 %s" % (rel(path), key))

        check_enum(data.get("主要归属类型"), OWNER_TYPES, path, "主要归属类型", errors)
        check_enum(data.get("主要内容类型"), CONTENT_TYPES, path, "主要内容类型", errors)
        check_enum(data.get("保存层级"), SAVE_LEVELS, path, "保存层级", errors)
        check_enum(data.get("数据等级"), DATA_LEVELS, path, "数据等级", errors)
        check_enum(data.get("适用范围类型"), SCOPE_TYPES, path, "适用范围类型", errors)
        check_enum(data.get("信息性质"), NATURES, path, "信息性质", errors)
        check_enum(data.get("核验结论"), VERIFY_CONCLUSIONS, path, "核验结论", errors)
        check_enum(data.get("信息有效状态"), VALIDITY_STATES, path, "信息有效状态", errors)
        if "记录管理状态" in data:
            check_enum(data.get("记录管理状态"), MGMT_STATES, path, "记录管理状态", errors)

        for key in ("创建日期", "更新日期", "信息发生日期", "有效起始日期", "有效结束日期"):
            if key in data:
                check_date_field(path, key, data.get(key), errors)

        try:
            if int(data.get("数据结构版本")) < 1:
                errors.append("%s：数据结构版本应大于 0" % rel(path))
        except (TypeError, ValueError):
            errors.append("%s：数据结构版本不是整数" % rel(path))
        try:
            if int(data.get("记录修订号")) < 1:
                errors.append("%s：记录修订号应大于 0" % rel(path))
        except (TypeError, ValueError):
            errors.append("%s：记录修订号不是整数" % rel(path))

        owner = as_text(data.get("主要归属类型"))
        owner_id = as_text(data.get("主要归属编号"))
        if owner == "项目" and not owner_id:
            errors.append("%s：项目归属必须填写 主要归属编号" % rel(path))
        if owner in {"用户", "助手"} and owner_id:
            warnings.append("%s：用户/助手归属的 主要归属编号 应为空" % rel(path))

        scope = as_text(data.get("适用范围类型"))
        scope_id = as_text(data.get("范围对象编号"))
        if scope == "全局" and scope_id:
            errors.append("%s：全局适用范围不应填写 范围对象编号" % rel(path))
        if scope in {"指定项目", "指定任务"} and not scope_id:
            errors.append("%s：%s 范围必须填写 范围对象编号" % (rel(path), scope))

        methods = data.get("核验方式")
        if methods:
            if isinstance(methods, str):
                methods = [methods]
            if not isinstance(methods, list):
                errors.append("%s：核验方式应为列表或字符串" % rel(path))
            else:
                for method in methods:
                    check_enum(method, VERIFY_METHODS, path, "核验方式", errors)

        sources = check_list_of_dicts(data.get("来源"), path, "来源", errors)
        if not sources:
            errors.append("%s：来源为空" % rel(path))
        for i, source in sources:
            for key in ("来源编号", "来源类型", "来源标识", "定位信息"):
                if not as_text(source.get(key)):
                    errors.append("%s：来源第 %d 项缺少 %s" % (rel(path), i, key))
            if "来源可访问状态" in source:
                check_enum(source.get("来源可访问状态"), SOURCE_ACCESS_STATES,
                           path, "来源可访问状态", errors)

        relations = check_list_of_dicts(data.get("关联关系"), path, "关联关系", errors)
        for i, relation in relations:
            for key in ("关系类型", "目标对象类型", "目标对象编号"):
                if not as_text(relation.get(key)):
                    errors.append("%s：关联关系第 %d 项缺少 %s" % (rel(path), i, key))
            relation_type = as_text(relation.get("关系类型"))
            target_type = as_text(relation.get("目标对象类型"))
            target_id = as_text(relation.get("目标对象编号"))
            if relation_type and relation_type not in RELATION_TARGETS:
                errors.append("%s：关联关系第 %d 项的关系类型 %s 不受控" % (
                    rel(path), i, relation_type))
            elif relation_type and target_type != RELATION_TARGETS[relation_type]:
                errors.append("%s：关联关系第 %d 项目标类型应为 %s" % (
                    rel(path), i, RELATION_TARGETS[relation_type]))
            if target_type == "记忆" and target_id == record_id:
                errors.append("%s：关联关系第 %d 项指向自身" % (rel(path), i))

        if as_text(data.get("保存层级")) == "核心记忆":
            for key in ("批准依据", "准入理由"):
                if not as_text(data.get(key)):
                    errors.append("%s：核心记忆缺少 %s" % (rel(path), key))

    return errors, warnings, "检查用户记录 %d 条（新格式 %d 条）" % (total, len(seen_ids))


def check_project():
    errors, warnings, total = [], [], 0
    base = os.path.join(ROOT, "项目")
    if not os.path.isdir(base):
        return ["项目/ 不存在"], [], "检查项目 0 个"
    for name in sorted(os.listdir(base)):
        pdir = os.path.join(base, name)
        if not os.path.isdir(pdir) or name.startswith("."):
            continue
        total += 1
        home = os.path.join(pdir, "项目首页.md")
        if not os.path.isfile(home):
            has_project_assets = any(
                os.path.exists(os.path.join(pdir, item))
                for item in ("项目记忆.md", "决策", "技能")
            )
            if has_project_assets:
                errors.append("项目/%s：已有项目资产但缺少 项目首页.md" % name)
            else:
                warnings.append("项目/%s：无 项目首页.md，按裸资料目录处理；纳入正式项目时补首页" % name)
            continue
        data, _, err = parse_front(home)
        if err:
            errors.append("项目/%s/项目首页.md：%s" % (name, err))
            continue
        state = data.get("项目状态")
        if state not in PROJECT_STATES:
            errors.append("项目/%s：项目状态 %s 不在允许值内" % (name, state))
    return errors, warnings, "检查项目 %d 个" % total


def check_skill():
    errors, warnings, total = [], [], 0
    canonical = "技能说明.md"
    legacy = "SKILL.md"
    for base in ("项目", "技能库"):
        for path in iter_md((base,), skip_history=True, skip_readonly=True):
            name = os.path.basename(path)
            if name not in {canonical, legacy}:
                continue
            pair = os.path.join(os.path.dirname(path), canonical if name == legacy else legacy)
            if name == legacy and os.path.isfile(pair):
                # 同目录已有 技能说明.md，SKILL.md 只作兼容副本，不作为独立技能。
                continue
            total += 1
            data, _, err = parse_front(path)
            if err:
                errors.append("%s：%s" % (rel(path), err))
                continue
            if name == legacy:
                warnings.append("%s：旧入口 SKILL.md；本地正本应为 技能说明.md（兼容读取，不阻断）" % rel(path))
                required = ("name", "description", "版本", "状态", "触发", "边界", "验收")
                for key in required:
                    if not data.get(key):
                        errors.append("%s：缺少 %s" % (rel(path), key))
                state = as_text(data.get("状态"))
                if state not in LEGACY_SKILL_STATES:
                    errors.append("%s：状态 %s 不在旧入口允许值内" % (rel(path), state))
            else:
                required = ("名称", "简介", "版本", "状态", "触发条件", "不适用条件", "验收标准")
                for key in required:
                    if not data.get(key):
                        errors.append("%s：缺少 %s" % (rel(path), key))
                state = as_text(data.get("状态"))
                if state not in SKILL_STATES:
                    errors.append("%s：状态 %s 不在允许值内" % (rel(path), state))
    return errors, warnings, "检查技能 %d 个" % total


def check_handoff():
    errors, warnings, total = [], [], 0
    base = os.path.join(ROOT, "任务", "交接")
    if not os.path.isdir(base):
        return [], [], "交接目录不存在，跳过"
    new_keys = ("目标与范围", "当前阶段", "关键决定", "重要产出",
                "未解决问题", "下一步", "恢复必读")
    old_keys = ("目标", "已完成", "未完成", "已确认决策", "关键文件", "下一步", "恢复所需上下文")
    for path in iter_md(("任务/交接",), skip_history=False, skip_readonly=True):
        data, _, err = parse_front(path)
        if err:
            continue
        if data.get("类型") != "任务交接":
            continue
        total += 1
        for key in ("编号", "状态"):
            if not data.get(key):
                errors.append("%s：缺少 %s" % (rel(path), key))
        state = as_text(data.get("状态"))
        if state and state not in HANDOFF_STATES:
            errors.append("%s：状态 %s 不在允许值内" % (rel(path), state))
        has_new = all(data.get(key) for key in new_keys)
        has_old = all(data.get(key) for key in old_keys)
        if not has_new and not has_old:
            warnings.append("%s：未完整填写七项最小信息；按旧格式兼容读取，更新时补齐" % rel(path))
    return errors, warnings, "检查交接 %d 份" % total


def strip_code(text):
    text = FENCED_CODE_RE.sub("", text)
    return INLINE_CODE_RE.sub("", text)


def resolve_link(target, source_path):
    target = target.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1].strip()
    if target.startswith(("http://", "https://", "mailto:", "#")):
        return True
    if "{{" in target or "}}" in target:
        return True
    # Markdown 链接可能带标题：path "title"。
    # 只剥离末尾的引号标题，不能按空格切分，否则含空格的路径会被截断。
    target = re.sub(r'\s+(["\'])(.*?)\1\s*$', '', target).strip()
    target = urllib.parse.unquote(target)
    target = target.split("#", 1)[0].split("?", 1)[0]
    if not target:
        return True
    if target in {"文件名", "x.webp", "图片文件名"}:
        return True

    candidates = []
    if os.path.isabs(target):
        candidates.append(target)
    else:
        candidates.append(os.path.join(os.path.dirname(source_path), target))
        candidates.append(os.path.join(ROOT, target))
    for candidate in candidates:
        if os.path.isfile(candidate) or os.path.isdir(candidate):
            return True

    clean = target.replace("\\", "").replace(".md", "")
    direct = os.path.join(ROOT, clean + ".md")
    if os.path.isfile(direct) or os.path.isfile(os.path.join(ROOT, clean)):
        return True
    if os.path.isdir(os.path.join(ROOT, clean)):
        return True

    base = os.path.basename(clean)
    ext = os.path.splitext(base)[1].lower()
    attachment_ext = {".webp", ".jpg", ".jpeg", ".png", ".gif", ".pdf",
                      ".xlsx", ".xls", ".epub", ".json", ".csv", ".mp4"}
    name = base if ext in attachment_ext else base + ".md"
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        if name in filenames:
            return True
    return False


def check_links():
    errors, warnings, total = [], [], 0
    for path in iter_md(ACTIVE_DIRS, skip_history=True, skip_readonly=True):
        text = strip_code(open(path, encoding="utf-8", errors="replace").read())
        wiki = WIKILINK_RE.findall(text)
        md = MDLINK_RE.findall(text)
        total += len(wiki) + len(md)
        for target in wiki:
            if target.startswith("#"):
                continue
            if not resolve_link(target, path):
                errors.append("%s：WikiLink 目标不存在 [[%s]]" % (rel(path), target))
        for target in md:
            if not resolve_link(target, path):
                errors.append("%s：Markdown 链接目标不存在 (%s)" % (rel(path), target))
    return errors, warnings, "检查内部链接 %d 条" % total


def iter_all_md():
    for dirpath, dirnames, filenames in os.walk(ROOT):
        rdir = rel(dirpath)
        if rdir == ".":
            rdir = ""
        parts = rdir.split("/") if rdir else []
        if any(p in SKIP_DIRS for p in parts):
            dirnames[:] = []
            continue
        if parts and parts[0] in RUNTIME_TOP_DIRS:
            dirnames[:] = []
            continue
        if rdir and os.path.exists(os.path.join(dirpath, ".git")):
            dirnames[:] = []
            continue
        for name in filenames:
            if name.endswith(".md"):
                yield os.path.join(dirpath, name)


def check_structure():
    errors, warnings, total = [], [], 0
    for name in sorted(os.listdir(ROOT)):
        if name in FORMAL_TOP_DIRS or name in RUNTIME_TOP_DIRS or name in ROOT_FILES:
            continue
        if name.startswith("."):
            continue
        full = os.path.join(ROOT, name)
        kind = "顶层目录" if os.path.isdir(full) else "根文件"
        warnings.append("%s %s 未登记" % (kind, name))
    for path in iter_all_md():
        total += 1
        if os.path.getsize(path) == 0:
            warnings.append("%s：0 字节 Markdown" % rel(path))
    covered = len(list(iter_md(ACTIVE_DIRS, skip_history=True, skip_readonly=True)))
    return errors, warnings, "顶层检查；库内 Markdown %d 份，门禁覆盖 %d 份" % (total, covered)


CHECKS = {
    "md": check_md,
    "memory": check_memory,
    "project": check_project,
    "skill": check_skill,
    "handoff": check_handoff,
    "links": check_links,
    "structure": check_structure,
}


def run(name):
    errors, warnings, summary = CHECKS[name]()
    print("\n[%s] %s：错误 %d，警告 %d" % (name, summary, len(errors), len(warnings)))
    for e in errors:
        print("  E %s" % e)
    for w in warnings:
        print("  W %s" % w)
    return len(errors)


def report():
    print("运行环境：%s，Python %s，PyYAML %s" % (
        sys.executable, sys.version.split()[0], getattr(yaml, "__version__", "未知")))
    total_err = 0
    for name in CHECKS:
        total_err += run(name)
    print("\n汇总：%s" % ("通过" if total_err == 0 else "存在 %d 个错误" % total_err))
    return total_err


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in list(CHECKS) + ["report"]:
        print(__doc__)
        return 2
    if sys.argv[1] == "report":
        return 1 if report() else 0
    return 1 if run(sys.argv[1]) else 0


if __name__ == "__main__":
    sys.exit(main())
