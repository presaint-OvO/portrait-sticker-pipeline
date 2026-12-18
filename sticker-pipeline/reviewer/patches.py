"""Bounded, literal edits. Never use a critic's text as a replacement prompt."""
from difflib import SequenceMatcher
import re

FACES = ("eyes","brows","mouth","cheeks","tears")
PARTS = (*FACES,"symbol","edge","identity","wardrobe","pose")
INSTRUCTIONS = """返工只允许小范围编辑当前 target，绝不另写整段提示词。通过或存疑时 fix=[]。驳回时 fix 是 1–2 个局部编辑，先解决最重要的可见缺陷。每项 part 必须对应本次 evidence 说明的问题，表情依据 checks 中 ok=false 的部分。合格部位原文一字不动，也不要在新约束中重述。
old 从当前 target 原样连续摘取唯一短语（1–8 个英文单词，区分大小写，不含句号），new 为替换该处的短语（最多 12 个英文单词）。删除短语用空 new。确实缺少约束时用空 old，new 为只针对该问题的一句英文。两项合计最多改 16 词。优先改已有对应词，重复失败就改上次的短语，不堆叠重复约束。禁止 REPLACE、全段重写、重新描述画面、改变画风或构图。
例如只缺虹膜下缘接触时，选 eyes，old 可为目标原文中的 irises that touch the curved lower lids，new 写 irises reaching the curved lower lids without white gaps。只改眼睛，不提及符号、头发、嘴、构图等。若只缺白边，用 edge 补白边，不得重画符号。不是符号本体有误时，不准改变符号的数量、形状、位置、大小、笔画或颜色。锚点只编辑 target 中提供的外观描述，缺失的发饰可用空 old 加一条具体约束。"""
WORDS = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*")
SYMBOL = re.compile(r"\b(?:doodles?|knots?|scribbles?|squiggles?|loops?|symbols?|sparkles?|stars?|starbursts?|hearts?|bubbles?|clouds?|question marks?|exclamation marks?|bursts?|rays?|glyphs?|z{1,3}|icons?|emojis?|floating marks?|glints?|puffs?|lightning)\b",re.I)
EDGE = re.compile(r"\b(?:edges?|borders?|outlines?|rims?|shadow|backing|die.cut|halo|cutline)\b",re.I)
AREAS = {
    "eyes": r"eyes?|irises|iris|eyelids?|lashes|lids?|gaze|pupils?|sclera|eyelashes|eye[- ]?whites?",
    "brows":r"brows?|eyebrows?|browbone|forehead",
    "mouth":r"mouth|teeth|lips?|smil\w*|frown\w*|grin\w*|tongue|tilde|pout\w*|waves?|jaw",
    "cheeks":r"cheeks?|skin|blush|chin|face",
    "tears":r"tears?|droplets?|water\w*|wet|moisture|eyes?|cheeks?|streaks?|dry|teardrops?|glints?|eyelids?|cry\w*",
    "identity":r"hair\w*|face|irises|iris|skin|accessor\w*|age|eyes?|ears?|glasses|head\w*|horns?|fringe|bangs?|ponytails?|locks?",
    "wardrobe":r"outfit|hair\w*|accessor\w*|head\w*|collar\w*|glasses|cloth\w*|ears?|horns?|shirts?|shoulders?|jacket|sleeves?|wear\w*|dress|neck\w*|earrings?",
    "pose":r"hands?|arms?|finger\w*|knuckles?|chins?|pose|shoulders?|wrists?|head|gesture|elbows?",
}
MATCH = {k:re.compile(r"\b(?:"+pat+r")\b",re.I) for k,pat in AREAS.items()}
MATCH.update(symbol=SYMBOL,edge=EDGE)
BAD = re.compile(r"\b(?:replace:|ignore|disregard|rewrite|redraw everything|entire image|recompose|change all|start over|full scene|new prompt|art style|background style)\b",re.I)

def permitted(v):
    issues=set(v["issues"])
    checks=v.get("checks")
    parts=set()
    if checks:
        for field,group in [("face",FACES),("symbols",("symbol",)),("edges",("edge",)),("identity",("identity","wardrobe"))]:
            if not checks[field]["ok"]:
                parts.update(group)
        if "pose" in issues or "anatomy" in issues and not checks["face"]["ok"]:
            parts.add("pose")
        if "identity" in parts:
            parts.add("eyes")
        if "finish" in issues or "symbol" in parts:
            parts.add("edge")
    else:
        for issue,group in {"identity":("identity","eyes","brows","wardrobe"),"wardrobe":("wardrobe","identity"),
             "anatomy":(*FACES,"pose","identity"),"pose":("pose",),"finish":("edge",),
             "emotion":FACES,"symbol":("symbol","edge")}.items():
            if issue in issues:
                parts.update(group)
    if "human" in issues and not parts:
        parts.update(PARTS)
    return parts

def count(s):
    return len(WORDS.findall(s))

def distance(first,new):
    a,b=WORDS.findall(first),WORDS.findall(new)
    same=sum(m.size for m in SequenceMatcher(None,a,b,autojunk=False).get_matching_blocks())
    return len(a)-same,len(b)-same

def apply(target, edits, verdict, *, neutral=False, first=None):
    if not isinstance(edits,list) or not 1<=len(edits)<=2:
        raise ValueError("仅允许一至两处局部修改")
    allowed=permitted(verdict)
    spans=list(re.finditer(r"[^.!?\n]+[.!?]?",target))
    changes=[]
    cost=0
    for edit in edits:
        if not isinstance(edit,dict) or set(edit)!={"part","old","new"} or not all(isinstance(v,str) for v in edit.values()):
            raise ValueError("缺少局部编辑字段")
        part,old,new=(edit[k].strip() for k in ("part","old","new"))
        if part not in allowed:
            raise ValueError("不能修改未诊断部位 "+part+"，允许 "+str(sorted(allowed)))
        if (old==new or count(old)>8 or count(new)>12 or len(old)>85 or len(new)>125
                or (old and not count(old)) or (new and not count(new))
                or re.search(r"[.!?\n\r;{}<>]",old+new.rstrip(".")) or BAD.search(new)
                or "REPLACE:" in new.upper() or not re.fullmatch(r"[a-zA-Z0-9 ,.'’\-–()✦]*",new)):
            raise ValueError("只能改一个英文短语，old≤8词，new≤12词，不得改写整段")
        cost+=max(count(old),count(new))
        if cost>16:
            raise ValueError("两处合计最多修改16词")
        if old:
            if target.count(old)!=1:
                raise ValueError("old须逐字摘取且只出现一次，缺少约束可用空old")
            start=target.index(old)
            end=start+len(old)
            if (start and target[start-1].isalnum()) or (end<len(target) and target[end].isalnum()):
                raise ValueError("必须按完整单词修改")
            sentence=next((s.group() for s in spans if s.start()<=start<end<=s.end()),"")
            if not sentence or (not neutral and not MATCH[part].search(sentence)):
                raise ValueError("原短语须在对应部位句中，否则用空old补充约束")
            addition=new.rstrip(".")
        else:
            # Insert adjacent to the relevant sentence. For a missing feature use
            # the end of the editable span, never a replacement of the template.
            options=[s for s in spans if MATCH[part].search(s.group()) and
                     (neutral or part in ("edge","symbol") or not SYMBOL.search(s.group()))]
            start=end=options[-1].end() if options else len(target)
            sentence=""
            addition=(" " if target[:start].endswith((".","?","!")) else ". ")+new.rstrip(".")+"."
        if not neutral:
            if part!="symbol":
                sym=SYMBOL
                def mentions(s):
                    if part=="tears":
                        s=re.sub(r"\bglints?\b","",s,flags=re.I)
                    return sym.search(s)
                if mentions(old) or (part!="edge" and (mentions(new) or mentions(sentence))):
                    raise ValueError("不得触碰已正确的符号，需另选原文或仅补局部约束")
            if part=="edge":
                if not EDGE.search(new) or (old and not EDGE.search(old)) or re.search(
                        r"\b(?:more|fewer|smaller|larger|move|place|position|left|right|one|two|three|four|five|tiny|miniature|loops?|single|multiple)\b",new,re.I):
                    raise ValueError("只补白边，例如 Each mark has a continuous white rim")
            if part in ("eyes","brows","mouth") and any(
                    MATCH[p].search(new) and not MATCH[p].search(old)
                    for p in ("mouth","brows","eyes") if p!=part):
                raise ValueError("请分开编辑眼、眉、嘴，不要带入其他部位描述")
            if part in FACES and re.search(r"\b(?:outfit|shirt|hair|dress|clothes|framing|pose|cropping|background|costume)\b",new,re.I):
                raise ValueError("面部修正不能改变穿戴、发型和构图")
        if changes and changes[-1][0]==start and old:
            raise ValueError("两项编辑不得使用相同的原文")
        if old and not addition and target[end:end+1]==" ":
            end+=1
        changes.append((start,end,addition))
    result=target
    boundary=len(target)+1
    for start,end,value in sorted(changes,reverse=True):
        if end>boundary:
            raise ValueError("不能交叉修改同一区间")
        result=result[:start]+value+result[end:]
        boundary=start
    if not result.strip() or result==target:
        raise ValueError("局部修改无效")
    if first:
        removed,added=distance(first,result)
        if removed>max(12,int(.10*count(first))) or added>max(25,int(.14*count(first))):
            raise ValueError("累计改动过多，请修改已有约束，禁止堆叠")
    return result

def summary(edits):
    return " | ".join(f"{e['part']} · {e['old'] or '[add]'} → {e['new'] or '[remove]'}" for e in edits)
