"""``DocxTemplate`` subclass with a fast ``map_tree`` for large templates.

Stock ``DocxTemplate.map_tree`` calls ``root.replace(body, tree)`` on
python-docx's lxml tree. On a template with a multi-megabyte ``document.xml``
(for example the Moderate SSPP blank, ~7.5 MB) that single call dominates the
render: roughly 100 s of a ~150 s render. This subclass serialises the root,
splices the rendered body in as text, and re-parses once (~0.2 s).

The result is canonical-XML identical to the stock path; see
``compliance/tests/test_docxtpl_fast.py``. Nothing is patched globally: only
callers that use :class:`FastDocxTemplate` get the new behaviour.
"""

from __future__ import annotations

from docx.oxml import parse_xml
from docxtpl import DocxTemplate
from lxml import etree

_BODY_OPEN = "<w:body>"
_BODY_CLOSE = "</w:body>"


class FastDocxTemplate(DocxTemplate):
    def map_tree(self, tree):
        root = self.docx._element
        full = etree.tostring(root).decode("utf-8")
        start = full.find(_BODY_OPEN)
        end = full.rfind(_BODY_CLOSE)
        if start < 0 or end < 0:
            return super().map_tree(tree)
        end += len(_BODY_CLOSE)
        new_body = etree.tostring(tree).decode("utf-8")
        new_root = parse_xml((full[:start] + new_body + full[end:]).encode("utf-8"))
        self.docx._part._element = new_root
        self.docx._element = new_root
        # python-docx caches the _Body proxy on Document.__body; reset it so it is rebuilt.
        self.docx._Document__body = None
        self.docx.__dict__.pop("_body", None)
