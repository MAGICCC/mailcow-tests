"""A small phone: talks ActiveSync (Exchange) to mailcow, as far as the tests need it.

Requests and answers are XML that is packed into a binary format (WBXML). Every tag has a number on a "page". Here the page
is written in front of the name, for example cal.Subject. Tags of the first page have no prefix.
"""
import secrets
import xml.etree.ElementTree as ET

import requests

from helpers import step

# From Microsoft's MS-ASWBXML. Pages that are not needed are missing, their tags are read as "page.number"
PAGES = {
    0: ("", {"Sync": 0x05, "Responses": 0x06, "Add": 0x07, "Change": 0x08, "Delete": 0x09, "Fetch": 0x0A, "SyncKey": 0x0B,
             "ClientId": 0x0C, "ServerId": 0x0D, "Status": 0x0E, "Collection": 0x0F, "Class": 0x10, "CollectionId": 0x12,
             "GetChanges": 0x13, "MoreAvailable": 0x14, "WindowSize": 0x15, "Commands": 0x16, "Options": 0x17,
             "FilterType": 0x18, "Collections": 0x1C, "ApplicationData": 0x1D, "DeletesAsMoves": 0x1E}),
    2: ("mail.", {"DateReceived": 0x0F, "DisplayTo": 0x11, "Importance": 0x12, "MessageClass": 0x13, "Subject": 0x14,
                  "Read": 0x15, "To": 0x16, "CC": 0x17, "From": 0x18}),
    4: ("cal.", {"AllDayEvent": 0x06, "BusyStatus": 0x0D, "DtStamp": 0x11, "EndTime": 0x12, "Location": 0x17,
                 "MeetingStatus": 0x18, "Reminder": 0x24, "Sensitivity": 0x25, "Subject": 0x26, "StartTime": 0x27,
                 "UID": 0x28}),
    6: ("estimate.", {"GetItemEstimate": 0x05, "Collections": 0x07, "Collection": 0x08, "CollectionId": 0x0A,
                      "Estimate": 0x0C, "Response": 0x0D, "Status": 0x0E}),
    7: ("folder.", {"DisplayName": 0x07, "ServerId": 0x08, "ParentId": 0x09, "Type": 0x0A, "Status": 0x0C, "Changes": 0x0E,
                    "Add": 0x0F, "Delete": 0x10, "Update": 0x11, "SyncKey": 0x12, "FolderSync": 0x16, "Count": 0x17}),
    17: ("base.", {"BodyPreference": 0x05, "Type": 0x06, "TruncationSize": 0x07, "Body": 0x0A, "Data": 0x0B,
                   "EstimatedDataSize": 0x0C, "Truncated": 0x0D}),
    21: ("send.", {"SendMail": 0x05, "SaveInSentItems": 0x08, "MIME": 0x10, "ClientId": 0x11, "Status": 0x12}),
}
NUMBERS = {prefix + name: (page, number) for page, (prefix, names) in PAGES.items() for name, number in names.items()}
NAMES = {place: name for name, place in NUMBERS.items()}
FOLDER_TYPES = {"2": "inbox", "4": "trash", "5": "sent", "8": "calendar", "9": "contacts"}


def pack(xml):
    """XML text to WBXML"""
    out, page = bytearray(b"\x03\x01\x6a\x00"), 0

    def add(element):
        nonlocal page
        new, number = NUMBERS[element.tag]
        if new != page:
            out.extend((0x00, new))
            page = new
        if element.text is None and not len(element):
            out.append(number)
            return
        out.append(number | 0x40)
        if element.tag == "send.MIME":  # a whole mail, with its length in front
            data, length = element.text.replace("\n", "\r\n").encode(), []
            size = len(data)
            while not length or size:
                length.insert(0, size & 0x7F | (0x80 if length else 0))
                size >>= 7
            out.extend(b"\xc3" + bytes(length) + data)
        elif element.text and element.text.strip():
            out.extend(b"\x03" + element.text.encode() + b"\x00")
        for child in element:
            add(child)
        out.append(0x01)
    add(ET.fromstring(xml))
    return bytes(out)


def unpack(data):
    """WBXML to an XML element"""
    root = ET.Element("answer")
    stack, page, i = [root], 0, 4
    while i < len(data):
        token = data[i]
        i += 1
        if token == 0x00:
            page, i = data[i], i + 1
        elif token == 0x01:
            stack.pop()
        elif token == 0x03:
            end = data.index(0, i)
            stack[-1].text = (stack[-1].text or "") + data[i:end].decode()
            i = end + 1
        elif token == 0xC3:
            size = 0
            while True:
                size, i = size << 7 | data[i] & 0x7F, i + 1
                if not data[i - 1] & 0x80:
                    break
            stack[-1].text = data[i:i + size].decode(errors="replace")
            i += size
        else:
            element = ET.SubElement(stack[-1], NAMES.get((page, token & 0x3F), f"page{page}.{token & 0x3F:02x}"))
            if token & 0x40:
                stack.append(element)
    return root[0]


class Phone:
    def __init__(self, url, address, password):
        self.url, self.address, self.device, self.keys = url, address, secrets.token_hex(8), {}
        self.http = requests.Session()
        self.http.auth, self.http.verify = (address, password), False

    def command(self, name, xml):
        """Returns the unpacked answer, or None if it is empty, which means that all went well"""
        r = self.http.post(self.url, params={"Cmd": name, "User": self.address, "DeviceId": self.device, "DeviceType": "e2e"},
                           data=pack(xml), timeout=120, headers={"MS-ASProtocolVersion": "14.1",
                                                                "Content-Type": "application/vnd.ms-sync.wbxml"})
        self.status = r.status_code
        return unpack(r.content) if r.ok and r.content else None

    def folders(self):
        """{"inbox": id, "calendar": id, ...}"""
        answer = self.command("FolderSync", "<folder.FolderSync><folder.SyncKey>0</folder.SyncKey></folder.FolderSync>")
        assert answer is not None, f"phone: the list of folders fails with HTTP {self.status}"
        found = {FOLDER_TYPES.get(f.findtext("folder.Type")): f.findtext("folder.ServerId") for f in answer.iter("folder.Add")}
        step(f"phone: HTTP {self.status}, folders: {', '.join(sorted(name for name in found if name))}")
        return found

    def sync(self, folder, commands=""):
        """Sends changes if there are any, returns the ones from the server: a list of <Add>, <Change>, <Delete>"""
        if folder not in self.keys:
            self.keys[folder] = "0"
            self.sync(folder)
        first = self.keys[folder] == "0"
        options = ("<GetChanges>1</GetChanges><WindowSize>100</WindowSize><Options><FilterType>0</FilterType>"
                   "<base.BodyPreference><base.Type>1</base.Type></base.BodyPreference></Options>")
        answer = self.command("Sync", f"<Sync><Collections><Collection><SyncKey>{self.keys[folder]}</SyncKey>"
                                      f"<CollectionId>{folder}</CollectionId>{'' if first else options}"
                                      f"{f'<Commands>{commands}</Commands>' if commands else ''}"
                                      "</Collection></Collections></Sync>")
        if answer is None:
            assert self.status == 200, f"phone: Sync fails with HTTP {self.status}"
            return []
        status = answer.findtext(".//Collection/Status") or answer.findtext("Status") or "1"
        if status == "3" and not first and not commands:
            step(f"phone: the server wants {folder} to be synced from the start")
            del self.keys[folder]
            return self.sync(folder)
        assert status == "1", f"phone: Sync of {folder} fails with status {status}"
        self.keys[folder] = answer.findtext(".//SyncKey") or self.keys[folder]
        for item in answer.iterfind(".//Responses/*"):
            step(f"phone: {item.tag.lower()} in {folder}: status {item.findtext('Status')}")
        found = answer.find(".//Commands")
        return list(found) if found is not None else []

    def send(self, msg):
        text = msg.as_bytes().decode().replace("&", "&amp;").replace("<", "&lt;")
        answer = self.command("SendMail", f"<send.SendMail><send.ClientId>{secrets.token_hex(8)}</send.ClientId>"
                                          f"<send.SaveInSentItems/><send.MIME>{text}</send.MIME></send.SendMail>")
        step(f"phone: send a mail to {msg['To']}: HTTP {self.status}")
        assert self.status == 200 and answer is None, "phone: sending fails: " + (ET.tostring(answer).decode() if answer is not None else "")
