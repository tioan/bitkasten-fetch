# The CLI; the unit tests (against tests/mock_bitkasten.py on loopback)
# run in the build.
{
  lib,
  python3Packages,
}:

let
  # The one version string lives in src/bitkasten_fetch/__init__.py.
  version = lib.pipe ../src/bitkasten_fetch/__init__.py [
    builtins.readFile
    (lib.splitString "\n")
    (lib.findFirst (lib.hasPrefix "__version__") "")
    (builtins.match ''__version__ = "(.*)"'')
    builtins.head
  ];
in
python3Packages.buildPythonApplication {
  pname = "bitkasten-fetch";
  inherit version;
  pyproject = true;

  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../pyproject.toml
      ../README.md
      ../LICENSE
      ../src
      ../tests
    ];
  };

  build-system = [ python3Packages.setuptools ];

  nativeCheckInputs = [ python3Packages.unittestCheckHook ];
  unittestFlags = [
    "-s"
    "tests"
  ];
  # The tests talk to a mock server on 127.0.0.1.
  __darwinAllowLocalNetworking = true;

  pythonImportsCheck = [ "bitkasten_fetch" ];

  meta = {
    description = "Unofficial client that copies new documents from a bitkasten archive into a folder";
    homepage = "https://github.com/tioan/bitkasten-fetch";
    license = lib.licenses.mit;
    mainProgram = "bitkasten-fetch";
    platforms = lib.platforms.unix;
  };
}
