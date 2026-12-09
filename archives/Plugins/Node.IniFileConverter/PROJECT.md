# Node.IniFileConverter

## Purpose

Developer utility node that converts encrypted `.rwi` settings files to readable `.ini` text
files and repackages edited `.ini` files back into `.rwi`. It reuses the `.rw` AES-GCM
format from `WorkflowFileCrypto` (shared key and magic; only the extension differs), so a
`.rwi` file is byte-compatible with the workflow encryption scheme.

## Contract Surface

- Display name: `Ini File Converter`
- Category: `C`
- Input pins:
  - `input_path_rwi`: path to an `.rwi` settings file (decrypts)
  - `input_path_ini`: path to an `.ini` settings file (encrypts)
- Output pins:
  - `output_path_ini`: generated sibling `.ini` absolute path
  - `output_path_rwi`: generated sibling `.rwi` absolute path
  - `output_string_json`: parsed INI content in the same flat string-array JSON shape emitted by `Node.ReadIniFile`
- Parameters:
  - `RwiPath` (`STRING`, default empty): static absolute `.rwi` path resolved once at `Run`
  - `IniPath` (`STRING`, default empty): static absolute `.ini` path resolved once at `Run`

## Behavior

- Each input sample is one conversion; the output file is a sibling of the input with the
  same base name, atomically replacing any existing destination.
- After a successful conversion, the INI plain text (decrypted text on the RWI side, read
  text on the INI side) is parsed to JSON and published through `output_string_json`, in
  addition to the path published on the corresponding path pin.
- The `RwiPath` and `IniPath` parameters are resolved once in `Run`. A non-empty parameter
  file is read and parsed to JSON and published through `output_string_json` only: no
  conversion file is written and no path pin fires. An empty parameter is skipped. The RWI
  parameter file is decrypted before parsing.
- Decrypted `.ini` text is written as BOM-less UTF-8, preserving CRLF line endings.
- A light content check rejects empty files and files with no section header and no
  content line; full INI syntax validation stays with Node.ReadIniFile at runtime.
- Conversion or parameter failures log an error and leave the node running; outputs publish
  only after a successful parse, and only when connected.
