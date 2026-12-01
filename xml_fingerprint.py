"""Excel 2003 XML（SpreadsheetML）数据指纹，算法版本 ``sheet-data-v1``。

只对「页签名，以及非空单元格的位置、类型、文本、公式」计算 SHA-256。字体、底色、
行高列宽、批注、视图等元数据都不参与计算：策划只改样式再提交 SVN，指纹不变；
改配置值、公式或单元格位置，指纹变化。

导表后台和 SheetMeld 共用这一个函数。本模块只依赖 Python 标准库，可以单独引入::

    from xml_fingerprint import fingerprint_xml

    with open("items.xml", "rb") as f:
        digest = fingerprint_xml(f.read())

算法合同 sheet-data-v1
----------------------
改动下面任何一条，既有指纹都会失效，必须同时升级 ``FINGERPRINT_VERSION``。

1. 工作表。按文档顺序遍历 ``Workbook/Worksheet``，命名空间为
   ``urn:schemas-microsoft-com:office:spreadsheet``，按 URI 匹配，前缀任意。每张表先
   追加记录 ``["s", 页签名]``（取 ``Worksheet/@ss:Name``），空页签也追加。
2. 坐标。遍历每张表的 ``Table/Row/Cell``，行列从 1 起算，每行的列号重新起算；
   ``Row/@ss:Index`` 与 ``Cell/@ss:Index`` 给出绝对位置；空行、空格子同样推进位置。
   横向合并后，下一个隐式列号是「当前列号 + 1 + ss:MergeAcross」，被合并覆盖的格子
   不复制内容。
3. 单元格。文本非空、或带 ``ss:Formula`` 的格子追加
   ``["c", 行号, 列号, 类型, 文本, 公式]``。类型取直接子节点 ``Data/@ss:Type``，公式取
   ``Cell/@ss:Formula``，属性缺失记为 ``null``；文本是该 ``Data`` 的
   ``"".join(data.itertext())``，没有 ``Data`` 时为空串。空格、解析后的换行和数值原文
   都原样保留，公式与缓存值都计入，仅含空格的文本也有意义。
4. 摘要。把 ``[FINGERPRINT_VERSION, records]`` 用
   ``json.dumps(..., ensure_ascii=False, separators=(",", ":"))`` 序列化，按 UTF-8
   编码（不加 BOM 和换行），取 SHA-256 的十六进制摘要。

合同没有规定、本实现的取舍
--------------------------
* ``Worksheet`` 缺少 ``ss:Name`` 时页签名记为 ``null``。
* ``ss:Index`` 不是 >= 1 的十进制整数，或 ``ss:MergeAcross`` 不是 >= 0 的十进制整数，
  视为格式错误，抛出 ``ValueError``。
* 同一个 ``Worksheet`` 下出现多个 ``Table`` 时依次处理，每个 ``Table`` 重新从第 1 行
  起算。
* 只依据合同里的 ``ss:Index`` 与 ``ss:MergeAcross`` 计算坐标，不处理 ``Row/@ss:Span``
  和 ``ss:MergeDown``（与 ``xml_parser.parse_workbook`` 一致）。
"""
import hashlib
import json
import xml.etree.ElementTree as ET

__all__ = ["FINGERPRINT_VERSION", "fingerprint_xml"]

FINGERPRINT_VERSION = "sheet-data-v1"

_SS_NS = "urn:schemas-microsoft-com:office:spreadsheet"


def _tag(local):
    return "{%s}%s" % (_SS_NS, local)


# ElementTree 会把任意前缀展开为 {命名空间 URI}本地名，元素和属性因此都按 URI 匹配。
_WORKBOOK = _tag("Workbook")
_WORKSHEET = _tag("Worksheet")
_TABLE = _tag("Table")
_ROW = _tag("Row")
_CELL = _tag("Cell")
_DATA = _tag("Data")
_NAME = _tag("Name")
_INDEX = _tag("Index")
_TYPE = _tag("Type")
_FORMULA = _tag("Formula")
_MERGE_ACROSS = _tag("MergeAcross")


def _parse_root(xml_bytes):
    """解析原始字节并校验根节点是 SpreadsheetML 的 Workbook。"""
    if isinstance(xml_bytes, (bytearray, memoryview)):
        xml_bytes = bytes(xml_bytes)
    if not isinstance(xml_bytes, bytes):
        # str 已经被调用方解码过，XML 声明里的编码不再起作用，得到的结果可能和原始
        # 字节不一致。要求传字节，让两个调用方走同一条「由解析器识别编码」的路径。
        raise TypeError("xml_bytes 必须是原始文件字节 bytes，实际为 %s"
                        % type(xml_bytes).__name__)
    try:
        root = ET.fromstring(xml_bytes)
    except (ET.ParseError, LookupError, ValueError) as exc:
        # pyexpat 对未知的编码声明抛 LookupError，对 GBK 等多字节编码抛 ValueError，
        # 它们和 ParseError 一样表示读不出 XML，统一成合同约定的 ValueError。
        raise ValueError("无法解析 XML: %s" % exc) from exc
    if root.tag != _WORKBOOK:
        raise ValueError("根节点不是 SpreadsheetML 的 Workbook: %s" % root.tag)
    return root


def _int_attr(raw, name, minimum):
    # 只接受 ASCII 十进制数字：int() 还会放过 "+5"、" 5"、"1_0"、全角数字等写法。
    value = int(raw) if raw.isascii() and raw.isdigit() else -1
    if value < minimum:
        raise ValueError("%s 必须是不小于 %d 的十进制整数，实际为 %r" % (name, minimum, raw))
    return value


def _collect_cells(table, records):
    row_no = 0
    for row in table.findall(_ROW):
        index = row.get(_INDEX)
        row_no = row_no + 1 if index is None else _int_attr(index, "Row/@ss:Index", 1)
        col_no = 0
        for cell in row.findall(_CELL):
            index = cell.get(_INDEX)
            col_no = col_no + 1 if index is None else _int_attr(index, "Cell/@ss:Index", 1)
            # find() 只看直接子节点，批注（Comment）里的 ss:Data 不会被误当成单元格值。
            data = cell.find(_DATA)
            if data is None:
                kind, text = None, ""
            else:
                kind, text = data.get(_TYPE), "".join(data.itertext())
            formula = cell.get(_FORMULA)
            if text or formula is not None:
                records.append(["c", row_no, col_no, kind, text, formula])
            # 空格子被合并时同样占位，所以不论是否生成记录，都要推进列号。
            merge = cell.get(_MERGE_ACROSS)
            if merge is not None:
                col_no += _int_attr(merge, "Cell/@ss:MergeAcross", 0)


def _collect_records(xml_bytes):
    """合同第 1~3 步：按文档顺序生成页签记录和单元格记录。"""
    root = _parse_root(xml_bytes)
    records = []
    for sheet in root.findall(_WORKSHEET):
        name = sheet.get(_NAME)
        records.append(["s", name])
        try:
            for table in sheet.findall(_TABLE):
                _collect_cells(table, records)
        except ValueError as exc:
            raise ValueError("工作表 %r: %s" % (name, exc)) from None
    return records


def _canonical_payload(xml_bytes):
    """合同第 4 步：返回参与哈希的 UTF-8 字节。单独成函数，便于对照合同排查差异。"""
    records = _collect_records(xml_bytes)  # 返回时 XML 树已经释放，序列化不必和它同时占内存
    return json.dumps([FINGERPRINT_VERSION, records], ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def fingerprint_xml(xml_bytes: bytes) -> str:
    """返回 64 个小写十六进制字符的 SHA-256 数据指纹。

    ``xml_bytes`` 是未经解码的原始文件字节，编码（UTF-8、UTF-16 等）由 XML 解析器按
    BOM 和 XML 声明识别。XML 格式错误、编码无法识别或根节点不是 SpreadsheetML 的
    ``Workbook`` 时抛出 ``ValueError``；传入 ``str`` 等非字节类型抛出 ``TypeError``。
    """
    return hashlib.sha256(_canonical_payload(xml_bytes)).hexdigest()
