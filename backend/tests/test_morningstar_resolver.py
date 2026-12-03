"""Tests for Morningstar autocomplete ID selection.

Regression: the resolver took the first NSE row for a query. Searching
``RELIANCE`` returned Reliance Broadcast Network (``0P0000NIOM``) before
Reliance Industries (``0P0000B1W1``), so fair value was fetched for the
wrong company and came back null.
"""

from __future__ import annotations

from app.services.morningstar_client import _select_nse_id


AUTOCOMPLETE_XML = """<?xml version="1.0" encoding="utf-8"?>
<NewDataSet>
  <Table>
    <ID>0P0000NIOM</ID>
    <Exchange>NSE</Exchange>
    <Ticker>RBN</Ticker>
    <Description>Reliance Broadcast Network Ltd</Description>
  </Table>
  <Table>
    <ID>0P0000B1W1</ID>
    <Exchange>NSE</Exchange>
    <Ticker>RELIANCE</Ticker>
    <Description>Reliance Industries Ltd</Description>
  </Table>
</NewDataSet>
"""


def test_prefers_exact_ticker_over_first_nse_row() -> None:
    assert _select_nse_id(AUTOCOMPLETE_XML, "RELIANCE") == "0P0000B1W1"


def test_matches_ticker_case_insensitively() -> None:
    assert _select_nse_id(AUTOCOMPLETE_XML, "reliance") == "0P0000B1W1"


def test_ignores_exact_ticker_on_a_non_nse_exchange() -> None:
    xml = """<NewDataSet>
      <Table>
        <ID>BSE-ID</ID>
        <Exchange>BSE</Exchange>
        <Ticker>RELIANCE</Ticker>
      </Table>
      <Table>
        <ID>NSE-ID</ID>
        <Exchange>NSE</Exchange>
        <Ticker>RELIANCE</Ticker>
      </Table>
    </NewDataSet>"""
    assert _select_nse_id(xml, "RELIANCE") == "NSE-ID"


def test_returns_none_when_only_a_name_prefix_matches() -> None:
    assert _select_nse_id(AUTOCOMPLETE_XML, "RELI") is None


def test_returns_none_for_an_unknown_symbol() -> None:
    assert _select_nse_id(AUTOCOMPLETE_XML, "NOTACOMPANY") is None
