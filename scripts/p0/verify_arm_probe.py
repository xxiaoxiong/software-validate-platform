"""Inspect the actual stripped Go ELF. Requires capstone and pyelftools."""
import hashlib
import sys
from pathlib import Path

from capstone import CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN, Cs
from elftools.elf.elffile import ELFFile

path = Path(sys.argv[1])
print("sha256", hashlib.sha256(path.read_bytes()).hexdigest())
with path.open("rb") as stream:
    elf = ELFFile(stream)
    assert elf["e_machine"] == "EM_AARCH64"
    section = elf.get_section_by_name(".text")
    data = section.data()
    decoder = Cs(CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN)
    for opcode, mnemonic in ((0x4E208400, "add"), (0x4E284800, "aese")):
        offset = data.index(opcode.to_bytes(4, "little") + bytes.fromhex("c0035fd6"))
        ins = list(decoder.disasm(data[offset:offset+8], section["sh_addr"] + offset))
        assert [i.mnemonic for i in ins] == [mnemonic, "ret"]
        for item in ins:
            print(f"0x{item.address:x}", item.bytes.hex(), item.mnemonic, item.op_str)
