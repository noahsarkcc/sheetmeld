"""xml_fingerprint 单元测试（sheet-data-v1 数据指纹）。

覆盖：
- 规范给出的三条验收指纹，以及第三例的序列化文本
- 应相同：样式、批注、富文本标签、文件编码、坐标写法等不影响数据的改动
- 应不同：类型、首尾空格、公式、缓存值、单元格位置、页签等影响数据的改动
- 坐标算法：隐式递增、ss:Index 绝对位置、横向合并、空行和空格子推进位置
- 错误处理：格式错误、编码无法识别、根节点不是 Workbook、非法 ss:Index 抛 ValueError
- 模块只依赖标准库，可以脱离本仓库单独引入

直接运行：python tests/test_xml_fingerprint.py
"""
import ast
import codecs
import hashlib
import json
import os
import sys
import unittest
from xml.sax.saxutils import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import xml_fingerprint
from xml_fingerprint import FINGERPRINT_VERSION, fingerprint_xml

# ── 规范给出的验收指纹 ──────────────────────────────────────────────────────
# 导表后台和 SheetMeld 共同遵守的基准，修改前必须两边一起确认。
EXPECTED_NUMBER_42 = "1111ee41a94ab0f85b319f77577336325d6549bc1f09eda3b7f2e1d347a4e21c"
EXPECTED_NUMBER_43 = "81849aa76a85930e1e5c0bc61d04d8a1a37616aa492ae2b6dfa2e6dcab4ce8d7"
EXPECTED_MERGED = "615ac6b885f3b609818511d8691fe7c0c552d5cf46bf64a9a4e6cb26ce93dd3a"
EXPECTED_MERGED_JSON = (r'["sheet-data-v1",[["s","配置"],["c",2,3,"String"," 火\n影 ",null],'
                        r'["c",2,5,"Number","2","=1+1"],["s","空表"]]]')

# ── 构造 SpreadsheetML 的小工具 ─────────────────────────────────────────────
# 文本、公式和附加属性都按原样写进 XML，需要转义的字符（& < " 等）由调用方负责。

SS_URI = "urn:schemas-microsoft-com:office:spreadsheet"
HTML_URI = "http://www.w3.org/TR/REC-html40"
NAMESPACES = ('xmlns="%s" xmlns:o="urn:schemas-microsoft-com:office:office" '
              'xmlns:x="urn:schemas-microsoft-com:office:excel" xmlns:ss="%s" '
              'xmlns:html="%s"' % (SS_URI, SS_URI, HTML_URI))


def cell(text=None, kind="String", index=None, merge=None, formula=None,
         style=None, attrs="", extra=""):
    """<Cell>。text 为 None 表示没有 Data；kind 为 None 表示 Data 没有 ss:Type；
    extra 追加在 Data 之后（如 Comment）。"""
    attributes = ""
    if style is not None:
        attributes += ' ss:StyleID="%s"' % style
    if index is not None:
        attributes += ' ss:Index="%s"' % index
    if merge is not None:
        attributes += ' ss:MergeAcross="%s"' % merge
    if formula is not None:
        attributes += ' ss:Formula="%s"' % formula
    attributes += attrs
    inner = ""
    if text is not None:
        type_attr = "" if kind is None else ' ss:Type="%s"' % kind
        inner += "<Data%s>%s</Data>" % (type_attr, text)
    inner += extra
    if not inner:
        return "<Cell%s/>" % attributes
    return "<Cell%s>%s</Cell>" % (attributes, inner)


def row(*cells, index=None, attrs=""):
    attributes = (' ss:Index="%s"' % index if index is not None else "") + attrs
    if not cells:
        return "<Row%s/>" % attributes
    return "<Row%s>%s</Row>" % (attributes, "".join(cells))


def sheet(name, *children, before="", after="", table_attrs=""):
    """<Worksheet>。children 通常是 row()，也可以混入 <Column> 这类 Table 子节点。"""
    return ('<Worksheet ss:Name="%s">%s<Table%s>%s</Table>%s</Worksheet>'
            % (name, before, table_attrs, "".join(children), after))


def book(*sheets, head="", encoding="UTF-8", namespaces=NAMESPACES):
    return ('<?xml version="1.0" encoding="%s"?>\n<?mso-application progid="Excel.Sheet"?>\n'
            '<Workbook %s>%s%s</Workbook>' % (encoding, namespaces, head, "".join(sheets)))


def merged_workbook(explicit=True, encoding="UTF-8"):
    """规范第三例：「配置」的 C2 是带首尾空格和换行的 String 并向右合并一格，E2 是带公式
    的 Number，另有空页签「空表」。explicit 为 False 时改用空行和空格子占位。"""
    text = " 火&#10;影 "
    formula_cell = cell("2", "Number", formula="=1+1")
    if explicit:
        rows = row(cell(text, index=3, merge=1), formula_cell, index=2)
    else:
        # 合并 D2 之后，隐式列号是 3 + 1 + 1 = 5，即 E2。
        rows = row() + row(cell(), cell(), cell(text, merge=1), formula_cell)
    return book(sheet("配置", rows), sheet("空表"), encoding=encoding)


def fp(xml_text):
    return fingerprint_xml(xml_text.encode("utf-8"))


def digest(*records):
    """按合同第 4 步独立计算期望指纹，让坐标测试可以直接断言记录内容。"""
    payload = json.dumps([FINGERPRINT_VERSION, list(records)], ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def S(name):
    return ["s", name]


def C(row_no, col_no, kind, text, formula=None):
    return ["c", row_no, col_no, kind, text, formula]


def read_fixture(name):
    with open(os.path.join(ROOT, "tests", "data", name), "rb") as f:
        return f.read()


class FingerprintCase(unittest.TestCase):
    def assertSameFingerprint(self, *docs):
        prints = [fp(doc) for doc in docs]
        self.assertEqual(len(set(prints)), 1, "指纹应当相同，实际为: %r" % prints)

    def assertAllDifferent(self, *docs):
        seen = {}
        for position, doc in enumerate(docs):
            result = fp(doc)
            if result in seen:
                self.fail("第 %d 份与第 %d 份文档的指纹相同，应当不同" % (seen[result], position))
            seen[result] = position

    def assertRecords(self, xml_text, *records):
        self.assertEqual(fp(xml_text), digest(*records))


# ── 验收：规范给出的基准 ────────────────────────────────────────────────────

class AcceptanceTests(FingerprintCase):
    def test_number_42(self):
        xml = book(sheet("Config", row(cell("42", "Number"))))
        self.assertEqual(fp(xml), EXPECTED_NUMBER_42)

    def test_number_43(self):
        xml = book(sheet("Config", row(cell("43", "Number"))))
        self.assertEqual(fp(xml), EXPECTED_NUMBER_43)

    def test_merged_cell_formula_and_empty_sheet(self):
        for explicit in (True, False):
            with self.subTest(explicit_index=explicit):
                self.assertEqual(fp(merged_workbook(explicit)), EXPECTED_MERGED)

    def test_merged_example_serializes_to_the_spec_text(self):
        payload = xml_fingerprint._canonical_payload(merged_workbook().encode("utf-8"))
        self.assertEqual(payload.decode("utf-8"), EXPECTED_MERGED_JSON)
        # 自检：规范里的序列化文本本身就应该得到验收指纹，确认上面的常量没有抄错。
        self.assertEqual(hashlib.sha256(EXPECTED_MERGED_JSON.encode("utf-8")).hexdigest(),
                         EXPECTED_MERGED)

    def test_result_is_64_lowercase_hex_characters(self):
        result = fp(book(sheet("S", row(cell("1")))))
        self.assertIsInstance(result, str)
        self.assertRegex(result, r"^[0-9a-f]{64}$")

    def test_empty_workbook_has_a_fingerprint(self):
        self.assertEqual(fp(book()), digest())


# ── 应相同：只改格式，不改数据 ──────────────────────────────────────────────

class InvariantTests(FingerprintCase):
    PLAIN = book(sheet("Items",
                       row(cell("ID"), cell("名称"), cell("数值")),
                       row(cell("1001", "Number"), cell("长剑"), cell("100", "Number"))))

    def test_styles_row_heights_and_column_widths(self):
        styles = ('<Styles><Style ss:ID="Default" ss:Name="Normal"><Alignment ss:Vertical="Bottom"/>'
                  '</Style><Style ss:ID="s21"><Font ss:FontName="宋体" x:CharSet="134" ss:Size="12" '
                  'ss:Color="#FF0000" ss:Bold="1"/><Interior ss:Color="#FFFF00" ss:Pattern="Solid"/>'
                  '</Style></Styles>')
        styled = book(
            sheet("Items",
                  '<Column ss:AutoFitWidth="0" ss:Width="120"/>',
                  row(cell("ID", style="s21"), cell("名称", style="s21"), cell("数值", style="s21"),
                      attrs=' ss:AutoFitHeight="0" ss:Height="30"'),
                  row(cell("1001", "Number", style="s21"), cell("长剑"),
                      cell("100", "Number", style="Default")),
                  table_attrs=' ss:ExpandedColumnCount="3" ss:ExpandedRowCount="2" x:FullColumns="1"'),
            head=styles)
        self.assertSameFingerprint(self.PLAIN, styled)

    def test_comments(self):
        comment = ('<Comment ss:Author="策划"><ss:Data xmlns="' + HTML_URI + '"><B><Font html:Face="Tahoma" '
                   'html:Size="9" html:Color="#000000">策划:</Font></B><Font html:Face="Tahoma" '
                   'html:Size="9" html:Color="#000000">%s</Font></ss:Data></Comment>')
        plain = book(sheet("S", row(cell("x"), cell("y"))))
        self.assertSameFingerprint(
            plain,
            book(sheet("S", row(cell("x", extra=comment % "999"), cell("y")))),
            book(sheet("S", row(cell("x", extra=comment % "改了批注"), cell("y", extra=comment % "")))))
        # 只有批注、没有数据的格子不生成记录。
        self.assertSameFingerprint(
            book(sheet("S", row(cell("y", index=2)))),
            book(sheet("S", row(cell(None, extra=comment % "只有批注"), cell("y")))))

    def test_rich_text_font_tags(self):
        def rich(inner):
            return ('<Cell><ss:Data ss:Type="String" xmlns="' + HTML_URI + '">' + inner
                    + '</ss:Data></Cell>')
        self.assertSameFingerprint(
            book(sheet("S", row(cell("Hello World")))),
            book(sheet("S", row(rich("Hello World")))),
            book(sheet("S", row(rich('<B>Hello</B><Font html:Face="宋体" html:Color="#FF0000"> Wor'
                                     '</Font><I>ld</I>')))),
            book(sheet("S", row(rich('Hel<B>lo</B> <U>World</U>')))))

    def test_utf8_and_utf16_files(self):
        utf16 = merged_workbook(encoding="UTF-16")
        variants = {
            "utf-8": merged_workbook().encode("utf-8"),
            "utf-8 with BOM": codecs.BOM_UTF8 + merged_workbook().encode("utf-8"),
            "utf-16 little endian with BOM": codecs.BOM_UTF16_LE + utf16.encode("utf-16-le"),
            "utf-16 big endian with BOM": codecs.BOM_UTF16_BE + utf16.encode("utf-16-be"),
            "utf-16 little endian without BOM": utf16.encode("utf-16-le"),
        }
        for name, raw in variants.items():
            with self.subTest(encoding=name):
                self.assertEqual(fingerprint_xml(raw), EXPECTED_MERGED)

    def test_single_byte_encoding_declaration(self):
        text = book(sheet("Items", row(cell("caf\u00e9"))), encoding="ISO-8859-1")
        self.assertEqual(fingerprint_xml(text.encode("latin-1")),
                         fp(book(sheet("Items", row(cell("caf\u00e9"))))))

    def test_explicit_index_and_placeholders_express_the_same_coordinates(self):
        explicit = book(sheet("S",
                              row(cell("x", index=3), index=2),
                              row(cell("y"), cell("z", index=4), index=5)))
        placeholders = book(sheet("S",
                                  row(),
                                  row(cell(), cell(), cell("x")),
                                  row(), row(),
                                  row(cell("y"), cell(), cell(), cell("z"))))
        self.assertSameFingerprint(explicit, placeholders)

    def test_merge_only_matters_through_the_column_it_skips(self):
        merged = book(sheet("S", row(cell("a", merge=2), cell("b"))))
        explicit = book(sheet("S", row(cell("a"), cell("b", index=4))))
        self.assertSameFingerprint(merged, explicit)
        # 纵向合并属性不影响坐标，也不入指纹。
        self.assertSameFingerprint(
            book(sheet("S", row(cell("a")))),
            book(sheet("S", row(cell("a", attrs=' ss:MergeDown="3"')))))

    def test_empty_cells_are_equivalent_to_missing_cells(self):
        with_empties = book(sheet("S", row(
            cell("a"), cell(""), cell(None, style="s1"), cell(None, attrs=' ss:HRef="http://x"'),
            '<Cell><Data ss:Type="String"/></Cell>', cell("d"))))
        sparse = book(sheet("S", row(cell("a"), cell("d", index=6))))
        self.assertSameFingerprint(with_empties, sparse)

    def test_namespace_prefix_and_attribute_prefix(self):
        # 命名空间按 URI 匹配，前缀可变；元素和属性都一样。
        prefixed = ('<?xml version="1.0" encoding="UTF-8"?>'
                    '<s:Workbook xmlns:s="' + SS_URI + '"><s:Worksheet s:Name="Config"><s:Table><s:Row>'
                    '<s:Cell><s:Data s:Type="Number">42</s:Data></s:Cell></s:Row></s:Table>'
                    '</s:Worksheet></s:Workbook>')
        mixed = ('<Workbook xmlns="' + SS_URI + '" xmlns:q="' + SS_URI + '"><Worksheet q:Name="Config">'
                 '<Table><Row><Cell><Data q:Type="Number">42</Data></Cell></Row></Table></Worksheet>'
                 '</Workbook>')
        self.assertEqual(fp(prefixed), EXPECTED_NUMBER_42)
        self.assertEqual(fp(mixed), EXPECTED_NUMBER_42)

    def test_pretty_printed_source(self):
        pretty = ("<?xml version='1.0' encoding='UTF-8' standalone='yes'?>\r\n"
                  "<!-- 导出于 Excel -->\r\n"
                  "<Workbook xmlns:ss='" + SS_URI + "' xmlns='" + SS_URI + "'>\r\n"
                  "  <Worksheet ss:Name='Config'>\r\n"
                  "    <Table>\r\n"
                  "      <Row>\r\n"
                  "        <!-- A1 -->\r\n"
                  "        <Cell>\r\n"
                  "          <Data ss:Type='Number'>42</Data>\r\n"
                  "        </Cell>\r\n"
                  "      </Row>\r\n"
                  "    </Table>\r\n"
                  "  </Worksheet>\r\n"
                  "</Workbook>\r\n")
        self.assertEqual(fp(pretty), EXPECTED_NUMBER_42)

    def test_workbook_and_worksheet_metadata(self):
        head = ('<DocumentProperties xmlns="urn:schemas-microsoft-com:office:office"><Author>策划A'
                '</Author><LastAuthor>策划B</LastAuthor><Created>2026-01-01T00:00:00Z</Created>'
                '</DocumentProperties><ExcelWorkbook xmlns="urn:schemas-microsoft-com:office:excel">'
                '<WindowHeight>12000</WindowHeight><WindowWidth>24000</WindowWidth>'
                '</ExcelWorkbook><Names><NamedRange ss:Name="Print_Titles" ss:RefersTo="=Items!R1"/>'
                '</Names>')
        after = ('<WorksheetOptions xmlns="urn:schemas-microsoft-com:office:excel"><Selected/>'
                 '<FreezePanes/><FrozenNoSplit/><SplitHorizontal>1</SplitHorizontal>'
                 '<TopRowBottomPane>1</TopRowBottomPane><ActivePane>2</ActivePane></WorksheetOptions>'
                 '<AutoFilter x:Range="R1C1:R2C3" xmlns="urn:schemas-microsoft-com:office:excel"/>')
        noisy = book(
            sheet("Items",
                  row(cell("ID"), cell("名称"), cell("数值")),
                  row(cell("1001", "Number"), cell("长剑"), cell("100", "Number")),
                  before='<Names><NamedRange ss:Name="Local" ss:RefersTo="=Items!R1C1"/></Names>',
                  after=after, table_attrs=' ss:DefaultColumnWidth="54" ss:DefaultRowHeight="14.25"'),
            head=head)
        self.assertSameFingerprint(self.PLAIN, noisy)

    def test_line_breaks_are_normalized_by_the_xml_parser(self):
        # 按 XML 规范，文本里字面的 CRLF / LF 解析后都是 LF，与 &#10; 一致。
        self.assertSameFingerprint(
            book(sheet("S", row(cell("a&#10;b")))),
            book(sheet("S", row(cell("a\nb")))),
            book(sheet("S", row(cell("a\r\nb")))))

    def test_fixture_files_ignore_decoration(self):
        base = read_fixture("base.xml")
        decorated = (base
                     .replace(b"<Worksheet ", b'<Styles><Style ss:ID="s1"><Font ss:Bold="1"/><Interior '
                              b'ss:Color="#FFFF00" ss:Pattern="Solid"/></Style></Styles><Worksheet ', 1)
                     .replace(b"<Cell>", b'<Cell ss:StyleID="s1">'))
        self.assertNotEqual(decorated, base)
        self.assertEqual(fingerprint_xml(decorated), fingerprint_xml(base))
        # 三方夹具的数据各不相同，指纹也各不相同。
        prints = {fingerprint_xml(read_fixture(name))
                  for name in ("base.xml", "mine.xml", "theirs.xml")}
        self.assertEqual(len(prints), 3)


# ── 应不同：数据变了，指纹必须变 ────────────────────────────────────────────

class SensitivityTests(FingerprintCase):
    @staticmethod
    def one_cell(text, kind="String", **kwargs):
        return book(sheet("S", row(cell(text, kind, **kwargs))))

    def test_value_change(self):
        self.assertAllDifferent(self.one_cell("42", "Number"), self.one_cell("43", "Number"),
                                self.one_cell("42.0", "Number"), self.one_cell("042", "Number"))

    def test_type_change_with_the_same_value(self):
        self.assertAllDifferent(self.one_cell("42", "Number"), self.one_cell("42", "String"),
                                self.one_cell("42", "Boolean"), self.one_cell("42", None))

    def test_leading_and_trailing_spaces(self):
        self.assertAllDifferent(self.one_cell(" x "), self.one_cell("x "),
                                self.one_cell(" x"), self.one_cell("x"))

    def test_whitespace_only_text(self):
        self.assertAllDifferent(book(sheet("S", row())), self.one_cell(" "), self.one_cell("  "),
                                self.one_cell("&#9;"), self.one_cell("&#10;"))

    def test_line_break_characters(self):
        self.assertAllDifferent(self.one_cell("a b"), self.one_cell("a&#10;b"),
                                self.one_cell("a&#13;&#10;b"), self.one_cell("a&#13;b"))

    def test_formula_change_with_the_same_cached_value(self):
        self.assertAllDifferent(
            self.one_cell("2", "Number", formula="=1+1"),
            self.one_cell("2", "Number", formula="=2*1"),
            self.one_cell("2", "Number", formula="=1+1+0"),
            self.one_cell("2", "Number"))

    def test_cached_value_change_with_the_same_formula(self):
        self.assertAllDifferent(self.one_cell("2", "Number", formula="=A1+1"),
                                self.one_cell("3", "Number", formula="=A1+1"))

    def test_formula_without_cached_value(self):
        self.assertAllDifferent(book(sheet("S", row())),
                                self.one_cell(None, formula="=A1"),
                                self.one_cell(None, formula="=A2"))

    def test_moving_a_non_empty_cell(self):
        def at(row_no, col_no):
            return book(sheet("S", row(cell("x", index=col_no), index=row_no)))
        self.assertAllDifferent(at(1, 1), at(1, 2), at(2, 1), at(2, 2), at(3, 2), at(2, 3))

    def test_inserting_or_dropping_an_empty_row(self):
        header = row(cell("ID"), cell("Name"))
        data = row(cell("1"), cell("a"))
        self.assertAllDifferent(book(sheet("S", header, data)),
                                book(sheet("S", row(), header, data)),
                                book(sheet("S", header, row(), data)),
                                book(sheet("S", data, header)))

    def test_swapping_cells_between_columns(self):
        self.assertAllDifferent(book(sheet("S", row(cell("a"), cell("b")))),
                                book(sheet("S", row(cell("b"), cell("a")))))

    def test_sheet_names_order_and_empty_sheets(self):
        data = sheet("Data", row(cell("x")))
        self.assertAllDifferent(
            book(data, sheet("Empty")),
            book(sheet("Empty"), data),                       # 调序
            book(data),                                       # 删除空页签
            book(data, sheet("Renamed")),                     # 重命名空页签
            book(data, sheet("Empty"), sheet("Empty2")),      # 新增空页签
            book(sheet("Data2", row(cell("x"))), sheet("Empty")))   # 重命名有数据的页签

    def test_same_cell_in_a_different_sheet(self):
        self.assertAllDifferent(
            book(sheet("A", row(cell("x"))), sheet("B", row(cell("y")))),
            book(sheet("A", row(cell("y"))), sheet("B", row(cell("x")))),
            book(sheet("A"), sheet("B", row(cell("x")), row(cell("y")))))

    def test_text_case(self):
        self.assertAllDifferent(self.one_cell("Abc"), self.one_cell("abc"))


# ── 记录内容：坐标与单元格取值 ──────────────────────────────────────────────

class RecordTests(FingerprintCase):
    def test_positions_start_at_one_and_restart_for_each_row(self):
        xml = book(sheet("S", row(cell("a"), cell("b")), row(cell("c"))))
        self.assertRecords(xml, S("S"), C(1, 1, "String", "a"), C(1, 2, "String", "b"),
                           C(2, 1, "String", "c"))

    def test_empty_rows_and_cells_advance_the_position(self):
        xml = book(sheet("S", row(), row(cell(), cell(), cell("x"))))
        self.assertRecords(xml, S("S"), C(2, 3, "String", "x"))

    def test_row_index_is_absolute(self):
        xml = book(sheet("S", row(cell("a"), index=5), row(cell("b")), row(cell("c"), index=9)))
        self.assertRecords(xml, S("S"), C(5, 1, "String", "a"), C(6, 1, "String", "b"),
                           C(9, 1, "String", "c"))

    def test_cell_index_is_absolute(self):
        xml = book(sheet("S", row(cell("a", index=4), cell("b"), cell("c", index=9), cell("d"))))
        self.assertRecords(xml, S("S"), C(1, 4, "String", "a"), C(1, 5, "String", "b"),
                           C(1, 9, "String", "c"), C(1, 10, "String", "d"))

    def test_column_numbering_restarts_in_the_next_row(self):
        xml = book(sheet("S", row(cell("a", index=7)), row(cell("b"))))
        self.assertRecords(xml, S("S"), C(1, 7, "String", "a"), C(2, 1, "String", "b"))

    def test_merge_across_moves_the_next_implicit_column(self):
        # 下一个隐式列号 = 当前列号 + 1 + MergeAcross
        for merge, next_col in ((0, 2), (1, 3), (2, 4), (5, 7)):
            with self.subTest(merge_across=merge):
                xml = book(sheet("S", row(cell("a", merge=merge), cell("b"))))
                self.assertRecords(xml, S("S"), C(1, 1, "String", "a"),
                                   C(1, next_col, "String", "b"))

    def test_merge_of_an_empty_cell_still_takes_up_columns(self):
        xml = book(sheet("S", row(cell(None, merge=3), cell("b"))))
        self.assertRecords(xml, S("S"), C(1, 5, "String", "b"))

    def test_merge_after_an_explicit_index(self):
        xml = book(sheet("S", row(cell("a", index=2, merge=1), cell("b"))))
        self.assertRecords(xml, S("S"), C(1, 2, "String", "a"), C(1, 4, "String", "b"))

    def test_covered_cells_do_not_copy_the_content(self):
        xml = book(sheet("S", row(cell("a", merge=2))))
        self.assertRecords(xml, S("S"), C(1, 1, "String", "a"))

    def test_each_sheet_is_numbered_independently(self):
        xml = book(sheet("A", row(cell("x"))), sheet("B", row(cell("y"))))
        self.assertRecords(xml, S("A"), C(1, 1, "String", "x"), S("B"), C(1, 1, "String", "y"))

    def test_only_direct_children_on_the_documented_path_are_read(self):
        # Workbook/Worksheet 和 Table/Row/Cell 都只看直接子节点，嵌在其他元素里的同名节点忽略。
        nested = '<Extra><Worksheet ss:Name="Nested"><Table><Row><Cell><Data>1</Data></Cell></Row></Table></Worksheet></Extra>'
        wrapped_table = '<Extra><Table><Row><Cell><Data>2</Data></Cell></Row></Table></Extra>'
        wrapped_row = '<Extra><Row><Cell><Data>3</Data></Cell></Row></Extra>'
        wrapped_cell = '<Row><Extra><Cell><Data>4</Data></Cell></Extra><Cell><Data>5</Data></Cell></Row>'
        xml = book(
            '<Worksheet ss:Name="S">' + wrapped_table + '<Table>' + wrapped_row + wrapped_cell
            + '</Table></Worksheet>',
            nested)
        # 唯一落在合法路径上的是第 1 行第 1 个直接子 Cell；这些 Data 都没有 ss:Type。
        self.assertRecords(xml, S("S"), C(1, 1, None, "5"))

    def test_every_table_of_a_worksheet_is_read_in_order(self):
        # 合法的 SpreadsheetML 每页只有一个 Table；出现多个时不能静默丢掉后面的数据。
        xml = book('<Worksheet ss:Name="S"><Table>' + row(cell("a")) + '</Table><Table>'
                   + row(cell("b")) + '</Table></Worksheet>')
        self.assertRecords(xml, S("S"), C(1, 1, "String", "a"), C(1, 1, "String", "b"))

    def test_sheets_without_cells_still_get_a_record(self):
        xml = book('<Worksheet ss:Name="无表格"/>', sheet("空表"), sheet("空行", row(), row(cell())))
        self.assertRecords(xml, S("无表格"), S("空表"), S("空行"))

    def test_missing_sheet_name_is_null(self):
        xml = book("<Worksheet><Table><Row><Cell><Data>1</Data></Cell></Row></Table></Worksheet>")
        self.assertRecords(xml, S(None), C(1, 1, None, "1"))

    def test_type_formula_and_missing_attributes(self):
        xml = book(sheet("S", row(
            cell("x", kind=None),                 # Data 没有 ss:Type
            cell("1", "Number", formula="=1"),    # 公式和缓存值都记录
            cell(None, formula="=A1+1"),          # 只有公式，没有 Data
            cell(None, formula=""),               # 空的 ss:Formula 属性也算「带 ss:Formula」
            cell("", formula="=B1"))))            # 空 Data 加公式
        self.assertRecords(xml, S("S"),
                           C(1, 1, None, "x"),
                           C(1, 2, "Number", "1", "=1"),
                           C(1, 3, None, "", "=A1+1"),
                           C(1, 4, None, "", ""),
                           C(1, 5, "String", "", "=B1"))

    def test_empty_text_without_formula_leaves_no_record(self):
        xml = book(sheet("S", row(cell(""), cell(None), '<Cell><Data ss:Type="String"/></Cell>',
                                  cell("x"))))
        self.assertRecords(xml, S("S"), C(1, 4, "String", "x"))

    def test_only_the_direct_data_child_is_the_cell_value(self):
        comment = ('<Comment ss:Author="a"><ss:Data xmlns="' + HTML_URI + '">999</ss:Data></Comment>')
        xml = book(sheet("S", row(cell(None, extra=comment), cell("5", "Number", extra=comment))))
        self.assertRecords(xml, S("S"), C(1, 2, "Number", "5"))

    def test_rich_text_is_flattened_to_plain_text(self):
        xml = book(sheet("S", row('<Cell><ss:Data ss:Type="String" xmlns="' + HTML_URI + '">Hello '
                                  '<B>Wor<I>l</I>d</B>!</ss:Data></Cell>')))
        self.assertRecords(xml, S("S"), C(1, 1, "String", "Hello World!"))

    def test_text_is_kept_verbatim(self):
        text = " 火&#10;影 &amp;&lt;&#9;\U0001F600 "
        xml = book(sheet("S", row(cell(text))))
        self.assertRecords(xml, S("S"), C(1, 1, "String", " 火\n影 &<\t\U0001F600 "))

    def test_sheet_names_cannot_inject_records(self):
        name = 'a"],["c",1,1,"String","b",null],["s","c'
        xml = book(sheet(escape(name, {'"': "&quot;"})))
        self.assertRecords(xml, S(name))
        self.assertNotEqual(fp(xml), digest(S("a"), C(1, 1, "String", "b"), S("c")))

    def test_large_sheet_matches_the_reference_records(self):
        rows, records = [], [S("Big")]
        for r in range(1, 1501):
            cells = []
            for c in range(1, 21):
                if (r * c) % 5 == 0:
                    cells.append(cell())          # 空格子占位
                else:
                    text = "r%dc%d" % (r, c)
                    cells.append(cell(text))
                    records.append(C(r, c, "String", text))
            rows.append(row(*cells))
        self.assertRecords(book(sheet("Big", *rows)), *records)


# ── 输入与错误处理 ──────────────────────────────────────────────────────────

class InputTests(FingerprintCase):
    GOOD = book(sheet("S", row(cell("x")))).encode("utf-8")

    def test_bytes_like_inputs(self):
        expected = fingerprint_xml(self.GOOD)
        self.assertEqual(fingerprint_xml(bytearray(self.GOOD)), expected)
        self.assertEqual(fingerprint_xml(memoryview(self.GOOD)), expected)

    def test_text_input_raises_type_error(self):
        for bad in (self.GOOD.decode("utf-8"), None, 123, [self.GOOD]):
            with self.subTest(type=type(bad).__name__), self.assertRaises(TypeError):
                fingerprint_xml(bad)

    def test_malformed_xml_raises_value_error(self):
        cases = {
            "empty": b"",
            "blank": b"  \r\n",
            "plain text": b"not xml",
            "truncated": self.GOOD[:-15],
            "mismatched tags": self.GOOD.replace(b"</Table>", b"</Row>"),
            "text before the declaration": b"\n" + self.GOOD,
            "invalid character reference": self.GOOD.replace(b">x<", b">&#1;<"),
            "invalid utf-8 byte": self.GOOD.replace(b">x<", b">\xff<"),
            "unbound prefix": b'<Workbook xmlns="' + SS_URI.encode() + b'"><Worksheet ss:Name="S"/>'
                              b'</Workbook>',
        }
        for name, raw in cases.items():
            with self.subTest(case=name), self.assertRaises(ValueError) as caught:
                fingerprint_xml(raw)
            # 保留解析器的原始错误作为 __cause__，方便排查是哪份文件、哪里坏了。
            self.assertIsNotNone(caught.exception.__cause__)

    def test_wrong_or_unknown_encoding_raises_value_error(self):
        cases = {
            # 声明 UTF-8，实际是 UTF-16
            "declaration does not match": (codecs.BOM_UTF16_LE
                                           + book(sheet("S")).encode("utf-16-le")),
            # pyexpat 对未知编码抛 LookupError，必须转成 ValueError
            "unknown encoding": book(sheet("S"), encoding="no-such-encoding").encode("utf-8"),
            # pyexpat 对多字节编码抛 ValueError
            "multi-byte encoding": book(sheet("S"), encoding="GBK").encode("gbk"),
        }
        for name, raw in cases.items():
            with self.subTest(case=name), self.assertRaises(ValueError) as caught:
                fingerprint_xml(raw)
            self.assertIsNotNone(caught.exception.__cause__)

    def test_non_workbook_root_raises_value_error(self):
        cases = {
            "html": b"<html><body/></html>",
            "workbook without namespace": b"<Workbook/>",
            "workbook in another namespace": b'<Workbook xmlns="urn:schemas-microsoft-com:office:excel"/>',
            "spreadsheet namespace, wrong element": b'<Worksheet xmlns="' + SS_URI.encode() + b'"/>',
            "prefixed workbook in another namespace": b'<ss:Workbook xmlns:ss="urn:wrong"/>',
        }
        for name, raw in cases.items():
            with self.subTest(case=name), self.assertRaises(ValueError):
                fingerprint_xml(raw)

    def test_invalid_index_raises_value_error(self):
        for bad in ("0", "-1", "abc", "", "1.5", "+2", " 2", "1_0", "\uff12"):
            with self.subTest(index=bad):
                with self.assertRaisesRegex(ValueError, "Row/@ss:Index"):
                    fp(book(sheet("S", row(cell("x"), index=bad))))
                with self.assertRaisesRegex(ValueError, "Cell/@ss:Index"):
                    fp(book(sheet("S", row(cell("x", index=bad)))))

    def test_invalid_merge_across_raises_value_error(self):
        for bad in ("-1", "x", "", "1.5"):
            with self.subTest(merge_across=bad), self.assertRaisesRegex(ValueError, "MergeAcross"):
                fp(book(sheet("S", row(cell("x", merge=bad)))))

    def test_error_message_names_the_sheet(self):
        with self.assertRaisesRegex(ValueError, "配置"):
            fp(book(sheet("配置", row(cell("x", index="oops")))))


# ── 模块本身 ────────────────────────────────────────────────────────────────

class ModuleTests(unittest.TestCase):
    def test_public_api(self):
        self.assertEqual(FINGERPRINT_VERSION, "sheet-data-v1")
        self.assertEqual(sorted(xml_fingerprint.__all__), ["FINGERPRINT_VERSION", "fingerprint_xml"])

    def test_imports_only_the_standard_library(self):
        # 导表后台会单独引入这个文件：不能依赖本仓库的其他模块，也不能引入第三方包。
        # 需要新增标准库依赖时，在这里补充，同时确认导表后台的 Python 版本也提供。
        allowed = {"hashlib", "json", "xml"}
        with open(os.path.join(ROOT, "xml_fingerprint.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertLessEqual(imported, allowed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
