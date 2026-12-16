# Clew Plugin Registry

The list of plugins for [Clew](https://github.com/RutaTang/Clew). Each plugin's code stays in its author's own repository; this one holds an entry for each plugin, saying where its file is and exactly which file it is.

To learn what a plugin can do and how to make one, read [Clew's plugin guide](https://github.com/RutaTang/Clew/blob/main/docs/plugins.md).

## Install a plugin

In Clew, open **Settings → Plugins**. The plugins listed here are under **Plugin Registry**: press **Install** on one. Clew shows what the plugin adds, what it may read and what it connects to, and asks before it installs anything. When a later version is listed here, Clew installs it by itself, unless it wants to read more than you allowed or to connect to something new: then it asks you. You can turn this off in the plugin's settings.

## Add your plugin

You need a public GitHub repository with the plugin's source, and its built `.wasm` file.

1. **Find the file Clew built.** With your plugin's id in place of `todo-map`, it is here:
   - macOS: `~/Library/Application Support/clew/plugins/build/todo-map/todo-map.wasm`
   - Linux: `~/.local/share/clew/plugins/build/todo-map/todo-map.wasm`

   Its source is under `plugins/source/todo-map` in the same folder.
2. **Make a release** in your repository and attach the `.wasm` file to it.
3. **Add one file here**, `plugins/<your plugin's id>.toml`:

   ```toml
   repo = "https://github.com/ada/todo-map"
   version = "1.0.0"
   download = "https://github.com/ada/todo-map/releases/download/v1.0.0/todo-map.wasm"
   sha256 = "9f2c…"
   maintainers = ["ada"]
   ```

   - `version` is the one in your `plugin.toml`.
   - `sha256` is what `shasum -a 256 todo-map.wasm` prints.
   - `maintainers` are the GitHub accounts that may change this entry later.

   The name, description, permissions, commands and what it connects to are read from the file itself, so they are not written here.
4. **Open a pull request.** The checks download your file and read its details. A person then reviews it.

To run the same check first, with Python 3.11 or later:

```bash
python3 scripts/registry.py entry plugins/todo-map.toml
```

## Update or remove your plugin

Open a pull request that changes your entry's `version`, `download` and `sha256`, or deletes the entry. The version has to go up whenever the file changes. Leave the old release's file where it is until the update is merged.

Once the update is merged, Clew installs it for the people who have your plugin. It asks them first if the new version needs a permission the last one didn't, connects to a new address, or has another name. If your plugin moves to another repository, Clew takes it for another plugin: the people who have it remove it and install it again.

## What is checked

- The file is the one listed, by its SHA-256. If a release's file is replaced later, it no longer matches its entry.
- The file carries a plugin's details, and its id and version are the entry's.
- The file comes from a release of the repository the entry names.
- The pull request comes from one of the entry's maintainers, or from the registry's owner.

The checks do not run the plugin, and they do not prove that the file was built from the source beside it. Whether it loads, and whether its code keeps to the permissions it lists, Clew checks for itself before it installs it, and refuses it if not.

A plugin runs in a sandbox, and can only do what you allow: read the project's files, read its git history, and ask the services it lists, each after you connected it. Clew sends those requests itself and keeps your token; the plugin never has it.

If a listed plugin does something it should not, [open an issue](https://github.com/RutaTang/Clew-Plugin-Registry/issues).

## The index

After each merge, every entry is gathered into one file, kept on the branch `index`:

<https://raw.githubusercontent.com/RutaTang/Clew-Plugin-Registry/index/index.json>

`format` is the version of its layout, `1` now. New fields may be added to a format; a field that changes meaning or goes away takes a new number.
