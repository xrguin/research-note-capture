"""One optional, locally reviewed supplement to an already verified exchange."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import zlib

import conversation_hooks as hooks
import github_sender as sender
from labpilot.engine import encode
import relay_sender as relay
from relay_sender import require

LIMIT = 512 * 1024
PNG = b"\x89PNG\r\n\x1a\n"
RECEIPT = "archive/v1/attached/"


def read_figure(root, name):
    """Open only an explicitly selected project PNG. Never follow a link or search a folder."""
    if os.name != "posix":
        raise ValueError("Optional image attachments require POSIX file checks.")
    parts = name.split("/")
    require(name.lower().endswith(".png") and len(parts) <= 20 and
            all(p and not p.startswith(".") and "\\" not in p for p in parts))
    flags = os.O_RDONLY | os.O_NOFOLLOW
    folder = os.open(root, flags | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=folder)
            os.close(folder)
            folder = child
        info = os.stat(parts[-1], dir_fd=folder, follow_symlinks=False)
        require(stat.S_ISREG(info.st_mode))
        with os.fdopen(os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=folder), "rb") as stream:
            opened = os.fstat(stream.fileno())
            require(os.path.samestat(info, opened) and opened.st_nlink == 1 and
                    opened.st_uid == os.getuid() and 0 < opened.st_size <= LIMIT)
            data = stream.read(LIMIT + 1)
            require(len(data) == opened.st_size)
    finally:
        os.close(folder)
    return clean_png(data)


def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))


def clean_png(data):
    """Accept a narrow plot format. Discard optional metadata and re-encode the bounded pixels."""
    require(data.startswith(PNG) and len(data) <= LIMIT)
    offset, header, compressed = len(PNG), None, bytearray()
    while True:
        require(offset + 12 <= len(data))
        size, tag = struct.unpack(">I4s", data[offset:offset+8])
        body = data[offset+8:offset+8+size]
        require(data[offset:offset+12+size] == chunk(tag, body))
        offset += 12 + size
        if header is None:
            require(tag == b"IHDR" and size == 13)
            header = body
            width, height, depth, color, method, filters, interlace = struct.unpack(">IIBBBBB", header)
            require(0 < width <= 4096 and 0 < height <= 4096 and width*height <= 4194304 and
                    depth == 8 and color in (0, 2, 4, 6) and not (method or filters or interlace))
        elif tag == b"IDAT":
            compressed.extend(body)
        elif tag == b"IEND":
            require(not body and offset == len(data))
            break
        else:
            require(tag[:1].islower() and tag not in (b"acTL", b"fcTL", b"fdAT", b"tRNS"))
    stride = 1 + width * {0: 1, 2: 3, 4: 2, 6: 4}[color]
    decoder = zlib.decompressobj()
    try:
        pixels = decoder.decompress(compressed, stride * height + 1)
    except zlib.error:
        raise ValueError("Invalid PNG") from None
    require(len(pixels) == stride * height and decoder.eof and not decoder.unused_data and
            all(n <= 4 for n in pixels[::stride]))
    image = PNG + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")
    require(len(image) <= LIMIT)
    return base64.b64encode(image).decode("ascii"), (width, height)


def reference(text):
    # Only plain public-looking HTTPS addresses and bare DOIs. No fetching or URL credentials.
    require(len(text) <= 512 and hooks.allowed(text) and re.fullmatch(
        r"(?:10\.[0-9]{4,9}/[-a-zA-Z0-9._()/;:]+|https://(?:[A-Za-z0-9][A-Za-z0-9-]*\.)+"
        r"[A-Za-z]{2,63}(?:/[a-zA-Z0-9_./~():;-]*)?)", text))
    return text


def checksum(bundle):
    return relay._sha(json.dumps(bundle, sort_keys=True, separators=(",", ":")))


def verified(pub, host, account, project, origin, selection):
    grant, pair, parent = relay.exchange(pub, host, account, project, origin, selection)
    require(pub.control("archive/v1/receipt/" + pair["item"]) == parent)
    require(not pub.control(RECEIPT + pair["item"]))
    root = Path(project[1])
    with hooks.store(root) as history:
        require(hooks.installed(root, pair["client"], hooks.configured(history, pair["client"]), from_timer=True))
    return grant, pair, parent


def review(root, choice):
    """No network or lock while awaiting input. Store an approved snapshot, never a file path."""
    def select(approval=None):
        with sender.registry() as db:
            require(db is not None)
            account = sender.sender_id(db)
            project = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                                 (str(root),)).fetchone()
            require(project)
            with sender.workspace(root / sender.STATE, lock_timeout=3,
                                  allow_unbound=choice in ("status", "cancel")) as (pub, host):
                if choice in ("status", "cancel"):
                    if choice == "cancel":
                        pub.set_control(sender.EXTRA_GRANT, "")
                    count, = pub.db.execute("SELECT COUNT(*) FROM controls WHERE key GLOB ?",
                                            (RECEIPT + "*",)).fetchone()
                    print(json.dumps(dict(project=project[0], queued=bool(pub.control(sender.EXTRA_GRANT)),
                                          verified_count=count)))
                    return
                require(not pub.control(sender.EXTRA_GRANT) and sys.stdin.isatty() and sys.stdout.isatty())
                origin, = db.execute("SELECT origin FROM relay WHERE confirmed=1").fetchone()
                require(db.execute("SELECT pin FROM destination").fetchall() ==
                        [(encode(relay.destination(origin, account)),)])
                selection = choice if choice in ("latest", *hooks.CONFIG) else int(choice)
                identity = verified(pub, host, account, project, origin, selection)
                if approval is None:
                    print("Private attachment for dashboard administrators at", origin)
                    print(json.dumps(identity[1], indent=2, ensure_ascii=True))
                    return identity
                prior, bundle = approval
                require(identity == prior)
                pub.set_control(sender.EXTRA_GRANT, encode([prior[0], bundle, checksum(bundle)]))
                print("Queued a private snapshot for the next eligible send. No upload performed.")

    selected = select()
    if selected is None:
        return
    _, pair, parent = selected
    print("Review your image locally first. Check all pixels for private details.")
    name = input("Project-relative PNG path, or Enter to skip: ")
    image = ""
    if name:
        image, dimensions = read_figure(root, name)
        print("Selected", json.dumps(name), dimensions, "SHA-256 of cleaned PNG",
              hashlib.sha256(base64.b64decode(image)).hexdigest())
    line = input("Up to 8 public HTTPS links or DOIs, separated by spaces, or Enter to skip: ")
    refs = list(dict.fromkeys(reference(value) for value in line.split()))
    require(len(refs) <= 8 and (image or refs))
    print("Extra references:", json.dumps(refs))
    bundle = dict(item=pair["item"], parent=parent, png=image, references=refs, workspace=pair["workspace"])
    if input("One permanent attachment per chat. Type ATTACH to approve, or Enter to cancel. ") != "ATTACH":
        print("Cancelled.")
        return
    if name:
        require(read_figure(root, name)[0] == image)
    select((selected, bundle))


def deliver(project, account, origin, token, version):
    with sender.workspace(Path(project[1]) / sender.STATE) as (pub, host):
        pending = pub.control(sender.EXTRA_GRANT)
        if not pending:
            return
        grant, bundle, digest = json.loads(pending)
        require(isinstance(bundle, dict) and isinstance(grant, list) and len(grant) == 2 and type(grant[0]) is int)

        def check():
            require(pub.control(sender.EXTRA_GRANT) == pending and checksum(bundle) == digest)
            live, pair, parent = verified(pub, host, account, project, origin, grant[0])
            require(live == grant and bundle["workspace"] == project[3] and
                    bundle["item"] == pair["item"] and bundle["parent"] == parent)

        check()
        scope = dict(project=project[0], workspace=project[3], version=version)
        policy = relay.request(origin, "chat-check", token, scope)
        if policy == dict(version=version, archive=0):
            return "waiting"
        require(policy == dict(version=version, archive=1))
        result = relay.request(origin, "attachment", token, dict(bundle, project=project[0], version=version), check)
        check()
        require(result == dict(item=bundle["item"], digest=digest))
        with pub.db:
            pub.db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)",
                               [(RECEIPT + bundle["item"], digest), (sender.EXTRA_GRANT, "")])
        return "verified"
