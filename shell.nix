{ pkgs ? import <nixpkgs> {} }:

pkgs.mkShell {
  name = "video-shot-capture-dev";

  buildInputs = with pkgs; [
    (python311.withPackages (ps: [
      ps.pyside6
      ps.opencv4
      ps.numpy
      ps.pytest
      ps.cryptography
      ps.pillow
      ps.scenedetect
      ps.pyav
    ]))
    ffmpeg
  ];

  shellHook = ''
    export PYTHONPATH="$PWD/src''${PYTHONPATH:+:$PYTHONPATH}"
    echo "video-shot-capture dev environment ready"
    echo "  Run GUI:   python -m video_shot_capture.app"
    echo "  Run tests: python -m pytest tests -q"
  '';
}
