"""Tests of registry.py: no network, and no Clew."""

import hashlib
import json
import pathlib
import re
import shutil
import tempfile
import unittest

import registry
from registry import Refused

REPO = "https://github.com/ada/todo-map"


def section(kind, body):
    """A section of a component, its length before it as WebAssembly writes it."""
    size, left = b"", len(body)
    while left > 0x7F:
        size, left = size + bytes([left & 0x7F | 0x80]), left >> 7
    return bytes([kind]) + size + bytes([left]) + body


def wasm(manifest, api="0.2.0", *more):
    """A plugin's file with the plugin.toml `manifest`, as much of it as is
    read: what it exports, and the section Clew puts last."""
    name = f"clew:plugin/commands@{api}".encode()
    exports = section(11, bytes([1, 0, len(name)]) + name + b"\x05\0\0")
    carried = section(0, bytes([len(registry.SECTION)]) + registry.SECTION + manifest.encode())
    return registry.COMPONENT + section(1, b"a module's code") + exports + carried + b"".join(more)


def released(version, text=None, rest=""):
    """A release of the plugin todo-map: its download address and its file,
    whose plugin.toml says `text` in [plugin], and `rest` after it."""
    said = {
        "id": "todo-map",
        "name": "TODO Map",
        "version": version,
        "description": "TODOs by who wrote them.",
        "permissions": ["read"],
        **(text or {}),
    }
    plugin = "".join(f"{k} = {json.dumps(v)}\n" for k, v in said.items())
    manifest = f'[plugin]\n{plugin}\n[[command]]\nid = "show"\ntitle = "Show TODOs"\n{rest}'
    return f"{REPO}/releases/download/v{version}/todo-map.wasm", wasm(manifest)


def entry(version="1.0.0", data=None, **changed):
    """The text of an entry listing that release."""
    url, made = released(version)
    fields = {
        "repo": REPO,
        "version": version,
        "download": url,
        "sha256": hashlib.sha256(data or made).hexdigest(),
        "maintainers": ["ada"],
        **changed,
    }
    return "".join(f"{k} = {json.dumps(v)}\n" for k, v in fields.items() if v is not None)


class Registry(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        self.files = dict(released(v) for v in ("1.0.0", "1.1.0", "0.9.0"))
        self.fetched = []

    def fetch(self, url):
        self.fetched.append(url)
        if url not in self.files:
            raise Refused("its file could not be downloaded: HTTP Error 404")
        return self.files[url]

    def folder(self, name, entries):
        plugins = self.root / name / "plugins"
        shutil.rmtree(plugins, ignore_errors=True)
        plugins.mkdir(parents=True)
        for file, text in entries.items():
            (plugins / file).write_text(text)
        return self.root / name

    def check(self, before, after, author="ada"):
        base, head = self.folder("base", before), self.folder("head", after)
        return registry.check(base, head, author, "keeper", self.fetch)

    def refused(self, why, before, after, **more):
        _, problems = self.check(before, after, **more)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(why, problems[0])

    def taken(self, before, after, **more):
        summaries, problems = self.check(before, after, **more)
        self.assertEqual(problems, [])
        return "\n".join(summaries)

    def test_a_new_plugin_is_taken_and_summed_up(self):
        said = self.taken({}, {"todo-map.toml": entry()})
        for words in ("### todo-map", "new plugin", "TODO Map 1.0.0", "permissions: read", "command: Show TODOs"):
            self.assertIn(words, said)
        self.assertNotIn("is not the account", said)

    def test_what_a_plugin_connects_to_is_summed_up(self):
        self.assertNotIn("connects to", self.taken({}, {"todo-map.toml": entry()}))
        asks = '[[connection]]\nid = "api"\naddress = "https://api.example.com"\n[[connection]]\nid = "own"\n'
        url, data = released("1.0.0", {"permissions": ["network"]}, asks)
        self.files[url] = data
        said = self.taken({}, {"todo-map.toml": entry(data=data)})
        self.assertIn("connects to: api.example.com, the user's own server", said)

    def test_an_entry_not_changed_is_not_looked_at(self):
        same = {"todo-map.toml": entry()}
        self.assertEqual(self.taken(same, same, author="mallory"), "")
        self.assertEqual(self.fetched, [])

    def test_only_a_maintainer_or_the_registrys_owner_changes_an_entry(self):
        old, new = {"todo-map.toml": entry()}, {"todo-map.toml": entry("1.1.0")}
        self.assertIn("1.0.0 to 1.1.0", self.taken(old, new))
        self.taken(old, new, author="ADA")
        self.taken(old, new, author="keeper")
        self.refused("mallory is not one of its maintainers", old, new, author="mallory")

    def test_nobody_becomes_a_maintainer_by_listing_themselves(self):
        self.refused(
            "mallory is not one of its maintainers (ada)",
            {"todo-map.toml": entry()},
            {"todo-map.toml": entry("1.1.0", maintainers=["mallory"])},
            author="mallory",
        )

    def test_an_entry_is_removed_by_those_who_may_change_it(self):
        old = {"todo-map.toml": entry()}
        self.assertIn("removed", self.taken(old, {}))
        self.refused("mallory is not one", old, {}, author="mallory")

    def test_a_new_plugin_from_anothers_repository_is_pointed_out(self):
        said = self.taken({}, {"todo-map.toml": entry(maintainers=["bob"])}, author="bob")
        self.assertIn("bob is not the account its repository is in", said)

    def test_a_changed_file_has_a_higher_version(self):
        new = {"todo-map.toml": entry("1.0.0")}
        self.refused("did not go up (1.1.0 to 1.0.0)", {"todo-map.toml": entry("1.1.0")}, new)
        rebuilt = released("1.0.0", {"description": "Rebuilt."})[1]
        self.files[released("1.0.0")[0]] = rebuilt
        self.refused("did not go up (1.0.0 to 1.0.0)", new, {"todo-map.toml": entry(data=rebuilt)})

    def test_what_a_reviewer_should_see_is_said(self):
        moved = "https://github.com/eve/todo-map"
        url = f"{moved}/releases/download/v1.1.0/todo-map.wasm"
        self.files[url] = released("1.1.0")[1]
        said = self.taken(
            {"todo-map.toml": entry()},
            {"todo-map.toml": entry("1.1.0", repo=moved, download=url, maintainers=["ada", "eve"])},
        )
        self.assertIn(f"repository changed, from {REPO}", said)
        self.assertIn("maintainers changed, from ada", said)

    def test_the_file_is_the_one_listed(self):
        self.refused("SHA-256 is", {}, {"todo-map.toml": entry(sha256="0" * 64)})
        self.files[released("1.0.0")[0]] = b"swapped"
        self.refused("SHA-256 is", {}, {"todo-map.toml": entry()})
        self.files.clear()
        self.refused("could not be downloaded", {}, {"todo-map.toml": entry()})

    def test_the_entry_says_what_the_file_says(self):
        self.refused("so the entry is plugins/todo-map.toml", {}, {"todos.toml": entry()})
        url, data = released("1.0.0")
        mislabelled = entry("2.0.0", data=data, download=url)
        self.refused("is version 1.0.0", {}, {"todo-map.toml": mislabelled})
        self.files[url] = b"not a plugin"
        self.refused("its file is not a plugin", {}, {"todo-map.toml": entry(data=b"not a plugin")})

    def test_the_form_of_an_entry(self):
        base = f"{REPO}/releases/download"
        for why, changed in {
            '"stars" is not a field': {"stars": 5},
            'it has no "sha256"': {"sha256": None},
            '"version" is not a string': {"version": 1},
            '"repo" is not a GitHub repository': {"repo": "https://example.com/ada/todo-map"},
            '"sha256" is not 64': {"sha256": "A" * 64},
            '"maintainers" names nobody': {"maintainers": []},
            "is not a GitHub login": {"maintainers": ["ada lovelace"]},
            '"download" is not a .wasm file': {"download": f"{base}/v1/../../x.wasm"},
        }.items():
            with self.subTest(why):
                self.refused(why, {}, {"todo-map.toml": entry(**changed)})
        for url in (
            "https://github.com/eve/todo-map/releases/download/v1/todo-map.wasm",
            f"{REPO}/raw/main/todo-map.wasm",
            f"{REPO}/releases/latest/download/todo-map.wasm",
            f"{base}/v1/todo-map.zip",
            f"{base}/v1/todo-map.wasm?x=.wasm",
            f"{base}/../todo-map.wasm",
        ):
            with self.subTest(url):
                self.refused('"download" is not', {}, {"todo-map.toml": entry(download=url)})
        self.assertEqual(self.fetched, [], "nothing is fetched for an entry refused")

    def test_only_plain_entries_stand_in_the_folder(self):
        self.refused("holds entries only", {}, {"notes.md": "hello"})
        self.refused("it is not TOML", {}, {"todo-map.toml": "hello"})
        self.refused("larger than", {}, {"todo-map.toml": entry() + "#" * 5000})

    def test_a_link_is_not_followed(self):
        head = self.folder("linked", {})
        secret = self.root / "secret"
        secret.write_text("token")
        (head / "plugins" / "todo-map.toml").symlink_to(secret)
        _, problems = registry.check(self.folder("none", {}), head, "ada", "keeper", self.fetch)
        self.assertIn("not a plain file", problems[0])
        self.assertNotIn("token", problems[0])

    def test_versions_are_ordered_as_clew_orders_them(self):
        ordered = ["0.9.0", "1.0.0-9", "1.0.0-alpha", "1.0.0-beta", "1.0.0-beta.9", "1.0.0-beta.10", "1.0.0", "1.2.0", "1.10.0"]
        self.assertEqual(sorted(reversed(ordered), key=registry.version_key), ordered)
        self.assertEqual(registry.version_key("1.0.0+a"), registry.version_key("1.0.0+b"))

    def test_the_index_lists_every_plugin(self):
        plugins = self.folder("all", {"todo-map.toml": entry(), ".gitkeep": ""}) / "plugins"
        made = registry.index(plugins, {}, self.fetch)
        self.assertEqual(made["format"], 1)
        (one,) = made["plugins"]
        url, data = released("1.0.0")
        self.assertEqual((one["id"], one["repo"], one["download"], one["size"]), ("todo-map", REPO, url, len(data)))

    def test_the_index_reads_again_only_what_changed(self):
        plugins = self.folder("all", {"todo-map.toml": entry()}) / "plugins"
        first = registry.index(plugins, {}, self.fetch)
        self.files.pop(released("1.0.0")[0])
        self.assertEqual(registry.index(plugins, first, self.fetch), first)
        (plugins / "todo-map.toml").write_text(entry("1.1.0"))
        second = registry.index(plugins, first, self.fetch)
        self.assertEqual(second["plugins"][0]["version"], "1.1.0")
        # An index of another layout is not taken from.
        gone = self.folder("gone", {"todo-map.toml": entry()}) / "plugins"
        with self.assertRaises(Refused):
            registry.index(gone, {**first, "format": 0}, self.fetch)

    def test_a_file_says_what_is_listed_of_it(self):
        manifest = """
            [plugin]
            id = "a1-b"
            name = "名前"
            version = "1.2.3-beta.1"
            description = "Says things."
            permissions = ["read", "something-new"]
            [plugin.translations.fr]
            description = "Dit des choses."
            [[command]]
            id = "a"
            title = "A"
            icon = "bolt"
            translations = { zh = "甲" }
            [[view]]
            id = "v"
            title = "V"
            [[connection]]
            id = "one"
            address = "https://api.example.com"
            [[connection]]
            id = "two"
            address = "https://api.example.com"
            [[connection]]
            id = "own"
        """
        self.assertEqual(registry.inspect(wasm(manifest, "0.17.0")), {
            "id": "a1-b",
            "name": "名前",
            "version": "1.2.3-beta.1",
            "description": "Says things.",
            "translations": {"fr": {"description": "Dit des choses."}},
            "permissions": ["read", "something-new"],
            "connects": ["api.example.com", "*"],
            "api": "0.17",
            "commands": [{"id": "a", "title": "A", "translations": {"zh": "甲"}}],
            "graphs": [],
            "views": [{"id": "v", "title": "V", "translations": {}}],
        })

    def test_what_clew_would_not_list_is_refused(self):
        for why, text, rest in (
            ('no "id"', {"id": "../x"}, ""),
            ('no "id"', {"id": "a--b"}, ""),
            ('no "version"', {"version": "one"}, ""),
            ('"name" is not one line', {"name": "Two\nlines"}, ""),
            ('"name" is not one line', {"name": "x" * 61}, ""),
            ('"description" is missing', {"description": 5}, ""),
            ('"permissions"', {"permissions": ["Read Everything"]}, ""),
            ('"title" is not one line', None, '[[graph]]\nid = "g"\ntitle = " "\n'),
            ("is not https://", None, '[[connection]]\nid = "c"\naddress = "http://example.com"\n'),
            ("is not https://", None, '[[connection]]\nid = "c"\naddress = "https://example.com/x"\n'),
        ):
            with self.subTest(why), self.assertRaisesRegex(Refused, re.escape(why)):
                registry.inspect(released("1.0.0", text, rest)[1])

    def test_what_is_no_plugin_is_refused(self):
        good = released("1.0.0")[1]
        another = section(0, bytes([len(registry.SECTION)]) + registry.SECTION + b"[plugin]")
        other_api = section(11, b"\x01\0\x1aclew:plugin/views@0.3.0\x05\0\0")
        for why, data in {
            "not a plugin": b"\0asm\x01\0\0\0",
            "it carries no plugin.toml": registry.COMPONENT,
            "it carries 2 plugin.toml": good + another,
            "which plugin API": good + other_api,
            "is damaged": good[:-3],
            "cannot be read": wasm("this is not TOML"),
        }.items():
            with self.subTest(why), self.assertRaisesRegex(Refused, re.escape(why)):
                registry.inspect(data)
        for end in range(len(good)):
            with self.subTest(end), self.assertRaises(Refused):
                registry.inspect(good[:end])


if __name__ == "__main__":
    unittest.main()
