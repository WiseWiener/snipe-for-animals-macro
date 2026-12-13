"""Writes packaging/version_info.txt (Windows executable metadata) from sfa_macro.__version__."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sfa_macro import APP_NAME, __version__  # noqa: E402

nums = [int(x) for x in re.findall(r"\d+", __version__)[:3]] + [0]
while len(nums) < 4:
    nums.append(0)
tup = tuple(nums[:4])
text = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(filevers={tup}, prodvers={tup}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Snipe for Animals Macro (unofficial fan tool)'),
      StringStruct('FileDescription', '{APP_NAME}'),
      StringStruct('FileVersion', '{__version__}'),
      StringStruct('InternalName', 'SnipeForAnimalsMacro'),
      StringStruct('LegalCopyright', 'Not affiliated with Roblox Corporation or Marde Studios'),
      StringStruct('OriginalFilename', '{APP_NAME}.exe'),
      StringStruct('ProductName', '{APP_NAME}'),
      StringStruct('ProductVersion', '{__version__}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
(ROOT / "packaging" / "version_info.txt").write_text(text, "utf-8")
print(f"version_info.txt written for {__version__}")
