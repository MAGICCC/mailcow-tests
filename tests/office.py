"""Makes small Word files, with or without a macro. The macro only says hello.

Office keeps macros in vbaProject.bin, a file with folders of its own ("compound file", MS-CFB) and with compressed source
code (MS-OVBA). Only as much of both as a virus scanner needs to find the macro."""
import io
import struct
import zipfile

MACRO = 'Attribute VB_Name = "Module1"\r\nSub AutoOpen()\r\n    MsgBox "Hello from the mailcow test suite"\r\nEnd Sub\r\n'
END, FREE, NONE = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFF


def compress(data):
    """Compressed in name only: a chunk without any repetitions, which every reader has to accept"""
    body = b"".join(b"\0" + data[i:i + 8] for i in range(0, len(data), 8))
    assert len(data) <= 3600, "needs more than one chunk"
    return b"\1" + struct.pack("<H", 0xB000 | (len(body) - 1)) + body


def record(number, data=b""):
    return struct.pack("<HI", number, len(data)) + data


def module_list(name):
    """The stream "dir": settings of the project and the list of its modules"""
    short, wide, number = name.encode(), name.encode("utf-16-le"), struct.Struct("<I").pack
    return b"".join((
        record(0x01, number(1)), record(0x02, number(0x409)), record(0x14, number(0x409)), record(0x03, b"\xe4\x04"),
        record(0x04, b"VBAProject"), record(0x05), record(0x40), record(0x06), record(0x3D), record(0x07, number(0)),
        record(0x08, number(0)), struct.pack("<HIIH", 0x09, 4, 1, 1), record(0x0C), record(0x3C),
        record(0x0F, b"\1\0"), record(0x13, b"\xff\xff"),
        record(0x19, short), record(0x47, wide), record(0x1A, short), record(0x32, wide), record(0x1C), record(0x48),
        record(0x31, number(0)), record(0x1E, number(0)), record(0x2C, b"\xff\xff"), record(0x21), record(0x2B),
        record(0x10)))


def entry(name, kind, right=NONE, child=NONE, start=0, size=0):
    """One line of the directory. kind: 1 folder, 2 file, 5 root"""
    wide = name.encode("utf-16-le")
    return struct.pack("<64sHBBIII36xIQ", wide, len(wide) + 2, kind, 1, NONE, right, child, start, size)


def vba_project(macro):
    """vbaProject.bin: a folder VBA with the source code, and the file PROJECT"""
    files = {"PROJECT": b'ID="{00000000-0000-0000-0000-000000000000}"\r\nModule=Module1\r\nName="VBAProject"\r\n',
             "dir": compress(module_list("Module1")), "Module1": compress(macro.encode()),
             "_VBA_PROJECT": b"\xcc\x61\xff\xff\0\0\0"}
    # files this small share one stream, in pieces of 64 bytes. The second table says which piece comes after which
    small, pieces, place = b"", [], {}
    for name, data in files.items():
        count = -(-len(data) // 64)
        place[name] = {"start": len(pieces), "size": len(data)}
        pieces += [*range(len(pieces) + 1, len(pieces) + count), END]
        small += data.ljust(count * 64, b"\0")
    sectors = -(-len(small) // 512)
    directory = b"".join((
        entry("Root Entry", 5, child=1, start=4, size=len(small)),
        entry("VBA", 1, right=2, child=3), entry("PROJECT", 2, **place["PROJECT"]),
        entry("dir", 2, right=4, **place["dir"]), entry("Module1", 2, right=5, **place["Module1"]),
        entry("_VBA_PROJECT", 2, **place["_VBA_PROJECT"]), entry("", 0), entry("", 0)))
    # sector 0: this table, 1 and 2: directory, 3: table of the pieces, from 4 on: the pieces
    table = [0xFFFFFFFD, 2, END, END, *range(5, 4 + sectors), END]
    assert len(table) <= 128 and len(pieces) <= 128
    header = struct.pack("<8s16xHHHHH6xIIIIIIIII", bytes.fromhex("d0cf11e0a1b11ae1"), 0x3E, 3, 0xFFFE, 9, 6,
                         0, 1, 1, 0, 4096, 3, 1, END, 0) + struct.pack("<109I", 0, *[FREE] * 108)

    def full(numbers):
        return struct.pack("<128I", *numbers, *[FREE] * (128 - len(numbers)))
    return header + full(table) + directory + full(pieces) + small.ljust(sectors * 512, b"\0")


def word_file(text, macro=None):
    """The bytes of a .docx, or with a macro of a .docm"""
    office, packages = "http://schemas.openxmlformats.org/officeDocument/2006", "http://schemas.openxmlformats.org/package/2006"
    word = "application/vnd.ms-word.document.macroEnabled" if macro else \
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{packages}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/>'
        f'<Override PartName="/word/document.xml" ContentType="{word}.main+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{packages}/relationships"><Relationship Id="rId1" '
        f'Type="{office}/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"}
    if macro:
        parts["word/_rels/document.xml.rels"] = f'<Relationships xmlns="{packages}/relationships"><Relationship Id="rId1" ' \
            'Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" Target="vbaProject.bin"/></Relationships>'
        parts["word/vbaProject.bin"] = vba_project(macro)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data if isinstance(data, bytes) else '<?xml version="1.0" encoding="UTF-8"?>\n' + data)
    return out.getvalue()
