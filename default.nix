{
  rev ? "0.1.0",
  lib,
  python3,
  installShellFiles,
  swappy,
  libnotify,
  slurp,
  wl-clipboard,
  cliphist,
  xdg-utils,
  grim,
  fuzzel,
  gpu-screen-recorder,
  ffmpeg,
  dconf,
  killall,
}:
let
  shortRev = builtins.substring 0 7 (lib.removeSuffix "-dirty" rev);
  pep440Version =
    if builtins.match "[0-9]+\\.[0-9]+\\.[0-9]+.*" rev != null
    then rev
    else "0.1.0+${shortRev}";
in
python3.pkgs.buildPythonApplication {
  pname = "zenith-cli";
  version = pep440Version;
  src = ./.;
  pyproject = true;

  build-system = with python3.pkgs; [
    hatch-vcs
    hatchling
  ];

  dependencies = with python3.pkgs; [
    materialyoucolor
    pillow
  ];

  pythonImportsCheck = ["zenith"];

  nativeBuildInputs = [installShellFiles];
  propagatedBuildInputs = [
    swappy
    libnotify
    slurp
    wl-clipboard
    cliphist
    xdg-utils
    grim
    fuzzel
    gpu-screen-recorder
    ffmpeg
    dconf
    killall
  ];

  env.SETUPTOOLS_SCM_PRETEND_VERSION = pep440Version;

  postInstall = ''
    if [ -f completions/zenith.fish ]; then
      installShellCompletion --fish completions/zenith.fish
    fi
  '';

  meta = {
    description = "Unified CLI for Zenith dotfiles and desktop system management";
    homepage = "https://github.com/zaeemali272/zenith-cli";
    license = lib.licenses.mit;
    mainProgram = "zenith";
    platforms = lib.platforms.linux;
  };
}
