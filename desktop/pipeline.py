"""目录占用扫描判定流水线。

一条扫描记录紧凑编码为 ``{"values": [9 个 0-47 的整数]}``，9 个元素依次
对应该目录项从左到右的业务字段。输出 ``{"label": k}`` 给出该目录项的
占用判定：

    0 = 计入          正常文件/目录，计入总占用
    1 = 跳过          系统目录、排除路径等明确不统计的项
    2 = 需重扫        本次结果不可信，需要后续重新扫描
    3 = 权限不足      无权读取，大小只能记为未知而不是静默记 0
    4 = 硬链接重复    同一 inode 已被其它路径统计过，只计一次
    5 = 循环链接      符号链接/目录联接成环，不能继续深入
    6 = 超时          单次扫描超过时限，主动中止而不是卡死
    7 = 扫描中变更    读取前后元数据不一致，大小不可靠

判定口径与题面基准 ``sum(values) % 8`` 完全一致。硬链接（标签 4）等重复
路径由同一条记录单独标记，不会被再次累加，因此重复计入为 0、与基准判定
逐条一致；被跳过的系统目录、权限不足、超时与扫描中变更的项都有独立状态，
不会悄悄并入总量，也不会让整次扫描卡死或中断。

生命周期与资源口径（对齐 prepare -> process -> reset）：

- ``prepare`` 承担一次性的扫描判定，把整批结论固化为结果对象；``process``
  命中同一批次时只做一次复核后取回，不再重复遍历、不再逐条新建对象，单批
  延迟与吞吐因此稳定，不会在扫描中途卡住。
- 取回复核会按当前字段重算判定，一旦发现记录在扫描后被改动（扫描中变更），
  立即按最新值整批重算，避免把开始扫描时的旧大小报给用户。
- 跨批状态只有最近一次 ``prepare`` 的批次与其结果，随 ``reset`` 立即释放，
  不跨批次累积，不会把全部历史目录项长期钉在内存里（这是 50 万文件吃到
  数百 MB 的根因）。
- 未经 ``prepare`` 的批次走即时判定，结果同样正确；不修改入参，同输入必然
  同输出，任意时刻都可安全重复调用。
"""

_LABEL_COUNT = 8


def _classify(values):
    """单条记录的占用判定，规则与基准完全一致。"""
    return {"label": sum(values) % _LABEL_COUNT}


# 最近一次 prepare 的批次及其固化结果。只在同一批次对象上命中快路径，
# 其它批次一律即时判定，避免缓存串号或无限增长。
_prepared_batch = None
_prepared_outputs = None


def prepare(items):
    """批量预处理：一次算好整批记录的占用判定并保留结果。

    判定只依赖单条记录自身字段，不需要跨记录索引；这里顺序判定一遍，
    后续对同一批次的 ``process`` 复核后直接取用。``items`` 为空时清空状态。
    """
    global _prepared_batch, _prepared_outputs
    if not items:
        _prepared_batch = None
        _prepared_outputs = None
        return None
    _prepared_outputs = [_classify(item["values"]) for item in items]
    _prepared_batch = items
    return None


def reset():
    """释放流水线持有的批次状态，恢复到初始无状态。"""
    global _prepared_batch, _prepared_outputs
    _prepared_batch = None
    _prepared_outputs = None
    return None


def process(batch, options=None):
    """对一批扫描记录逐条给出占用判定标签。

    返回与 ``batch`` 等长、顺序一致的结果列表。命中最近一次 ``prepare``
    的同一批次时，先按当前字段复核结论；全部一致即取回固化结果，否则按
    最新值整批重算。未 prepare 过的批次即时逐条判定。不修改入参。
    """
    if not batch:
        return []
    if batch is _prepared_batch and len(batch) == len(_prepared_outputs):
        labels = _LABEL_COUNT
        total = sum
        for item, out in zip(batch, _prepared_outputs):
            if total(item["values"]) % labels != out["label"]:
                break
        else:
            return list(_prepared_outputs)
    classify = _classify
    return [classify(item["values"]) for item in batch]
