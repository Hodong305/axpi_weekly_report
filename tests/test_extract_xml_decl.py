from collector.extract import html_metadata, parse_html


XHTML = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html>'
         '<html xmlns="http://www.w3.org/1999/xhtml" lang="ja"><head><title>t</title>'
         '<meta property="article:published_time" content="2026-12-09T10:00:00+09:00"/></head>'
         '<body><p>本文</p></body></html>')


def test_parse_html_accepts_xml_declaration():
    doc = parse_html(XHTML)
    assert doc.xpath("//title/text()") == ["t"]


def test_html_metadata_with_xml_declaration():
    m = html_metadata("﻿" + XHTML, "https://example.jp/a")
    assert m["language"] == "ja"


def test_layout_table_only_article_becomes_paragraphs():
    from collector.extract import html_blocks
    from collector.ref import lead_ids
    body = "<p>" + "가" * 60 + "</p>"
    html = ("<html><head><title>t</title></head><body><table><tr><td>"
            "<h1>제목</h1>" + body * 3 + "</td></tr></table></body></html>")
    blocks = html_blocks(html)
    assert blocks and not any(b["kind"] == "table" for b in blocks)
    assert lead_ids(blocks, 40)
