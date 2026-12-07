import struct
import sys
from pathlib import Path
from hypothesis import given, settings, strategies as st

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bridge"))
import printer


@given(st.binary(min_size=0, max_size=200))
def test_ipp_decode_never_crashes_unexpectedly(blob):
    try:
        status, groups = printer.ipp_decode(blob)
        assert isinstance(status, int)
        assert isinstance(groups, list)
    except ValueError:
        pass


@given(
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz-0123456789", min_size=1, max_size=30),
    st.lists(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-.", min_size=0, max_size=40), min_size=1, max_size=5),
)
def test_ipp_encode_decode_round_trip(uri_tail, requested):
    uri = "ipp://localhost:631/" + uri_tail
    pkt = printer.ipp_encode(printer.OP_GET_PRINTER_ATTRIBUTES, uri, requested)
    status, groups = printer.ipp_decode(pkt)
    assert status == printer.OP_GET_PRINTER_ATTRIBUTES
    attrs = printer.group(groups, 0x01)
    assert attrs["printer-uri"] == [uri]
    assert attrs["requested-attributes"] == requested


@given(st.text(min_size=0, max_size=80), st.text(min_size=0, max_size=80))
def test_text_with_language_respects_declared_text_len(lang_s, body_s):
    lb = lang_s.encode("utf-8")[:20]
    bb = body_s.encode("utf-8")[:60]
    raw = struct.pack(">H", len(lb)) + lb + struct.pack(">H", len(bb)) + bb + b"TRAILING_GARBAGE"
    decoded = printer.ipp_value(0x35, raw)
    assert decoded == printer.text(bb)


@given(st.text(min_size=0, max_size=200), st.integers(min_value=1, max_value=100))
def test_text_is_always_printable_and_bounded(s, limit):
    out = printer.text(s, limit)
    assert len(out) <= limit
    assert out.isprintable()
