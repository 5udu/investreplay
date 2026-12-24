"""按独立仓库跟踪清单复核公开文件、链接与构建产物。"""

import argparse
import re
import subprocess
import tarfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOP = set(
    ".env.example .gitattributes .gitignore CHANGELOG.md CONTRIBUTING.md LICENSE "
    "README.md SECURITY.md SOURCES.md pyproject.toml uv.lock".split()
)
TYPES = {
    ".github": {".yml", ".md"},
    "docs": {".md", ".png"},
    "evaluation": {".py", ".json", ".csv"},
    "examples": {".csv", ".json"},
    "methods": {".md"},
    "skills": {".md", ".toml"},
    "migrations": {".sql"},
    "src": {".py", ".js", ".css", ".html", ".svg"},
    "scripts": {".py"},
    "tests": {".py", ".json"},
}
SECRET = re.compile(
    rb"sk-[a-zA-Z0-9_-]{20,}|gh[pousr]_[a-zA-Z0-9]{25,}|github_pat_[A-Za-z0-9_]{30,}"
    rb"|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|[A-Za-z]:[\\/]Users[\\/][^\\/]+[\\/]"
)


def tracked() -> dict[str, bytes]:
    """仅接收本仓库已纳入版本管理、与索引一致的普通文件。"""

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=ROOT).decode("utf-8")

    if Path(git("rev-parse", "--show-toplevel").strip()).resolve() != ROOT:
        raise ValueError("请在独立的 InvestReplay Git 仓库中检查")
    git("diff", "--exit-code", "--name-only")
    files = {}
    for name in git("ls-files", "-z").split("\0")[:-1]:
        path = ROOT / name
        folder = name.split("/")[0]
        if not (
            name in TOP
            or name
            in {
                "config/defaults.toml",
                "config/deepseek.example.toml",
                "config/benchmark.toml",
                "scripts/serve-deepseek.ps1",
            }
            or path.suffix in TYPES.get(folder, set())
        ):
            raise ValueError(f"未允许的文件 {name}")
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            raise ValueError(f"异常路径 {name}")
        raw = path.read_bytes()
        if path.suffix != ".png" and SECRET.search(raw):
            raise ValueError(f"疑似凭据或个人路径 {name}")
        files[name] = raw
    missing = TOP - files.keys()
    if missing or files[".env.example"].splitlines()[-1:] != [b"DEEPSEEK_API_KEY="]:
        raise ValueError(f"检查根文件与空凭据模板 {missing}")
    for name, raw in files.items():
        if name.endswith(".md"):
            for link in re.findall(r"\]\(([^)\s]+)\)", raw.decode()):
                target = link.split("#")[0]
                if not target or target.startswith(("http://", "https://")):
                    continue
                dest = (
                    (ROOT / name).parent.joinpath(target).resolve().relative_to(ROOT).as_posix()
                )
                if dest not in files and not any(p.startswith(dest + "/") for p in files):
                    raise ValueError(f"链接目标缺失 {name} -> {target}")
    return files


def compare(actual: dict[str, bytes], expected: dict[str, bytes]) -> None:
    """先比对路径再逐字节比对原始内容。"""
    if diff := actual.keys() ^ expected.keys():
        raise ValueError(f"归档成员差异 {sorted(diff)}")
    for name, data in actual.items():
        if data != expected[name]:
            raise ValueError(f"归档内容改变 {name}")


def archives(folder: Path, files: dict[str, bytes]) -> None:
    """校验源码包及 wheel 内容，只豁免构建工具生成的指定元数据。"""
    config = tomllib.loads(files["pyproject.toml"].decode())
    stem = "research_agent-" + config["project"]["version"]
    with tarfile.open(folder / (stem + ".tar.gz")) as archive:
        entries = archive.getmembers()
        if any(not item.isfile() or not item.name.startswith(stem + "/") for item in entries):
            raise ValueError("源码包包含异常成员")
        source = {
            item.name.split("/", 1)[1]: archive.extractfile(item).read() for item in entries
        }
        if len(source) != len(entries):
            raise ValueError("源码包有重名文件")
        metadata = source.pop("PKG-INFO")
        compare(
            source,
            {k: v for k, v in files.items() if k not in {".env.example", ".gitattributes"}},
        )
    expected = {p[4:]: b for p, b in files.items() if p.startswith("src/")}
    for path, dest in config["tool"]["hatch"]["build"]["targets"]["wheel"][
        "force-include"
    ].items():
        for name, data in files.items():
            if name == path or name.startswith(path + "/"):
                expected[dest + name[len(path) :]] = data
    with zipfile.ZipFile(folder / (stem + "-py3-none-any.whl")) as wheel:
        package = {p: wheel.read(p) for p in wheel.namelist()}
        if len(package) != len(wheel.namelist()):
            raise ValueError("wheel 有重名文件")
        prefix = stem + ".dist-info/"
        for key in ("RECORD", "WHEEL", "entry_points.txt"):
            if SECRET.search(package.pop(prefix + key)):
                raise ValueError(f"异常 wheel 元数据 {key}")
        expected[prefix + "licenses/LICENSE"] = files["LICENSE"]
        expected[prefix + "METADATA"] = metadata
        compare(package, expected)
    print(f"sdist {len(entries)} / wheel {len(package) + 3}")


def main() -> None:
    """可选核对构建产物和生成独立源码 zip。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", type=Path)
    parser.add_argument("--zip", type=Path)
    args = parser.parse_args()
    files = tracked()
    print(f"Git {len(files)}")
    if args.dist:
        archives(args.dist, files)
    if args.zip:
        with zipfile.ZipFile(args.zip, "x", compression=zipfile.ZIP_DEFLATED) as out:
            for name, data in sorted(files.items()):
                out.writestr("investreplay/" + name, data)
        with zipfile.ZipFile(args.zip) as out:
            compare(
                {name.removeprefix("investreplay/"): out.read(name) for name in out.namelist()},
                files,
            )


if __name__ == "__main__":
    main()
