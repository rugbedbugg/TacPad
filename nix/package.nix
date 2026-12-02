{
  lib,
  stdenvNoCC,
  python3,
  makeWrapper,
}:
stdenvNoCC.mkDerivation {
  pname = "tacpad";
  version = "0.1.0";

  src = lib.fileset.toSource {
    root = ./..;
    fileset = lib.fileset.unions [
      ../layout.json
      ../tacpad.py
      ../tacpad_probe.py
      ../tacpad_hid_indicator.py
      ../tacpad_indicator.py
      ../test_tacpad.py
      ../test_tacpad_probe.py
      ../test_tacpad_hid_indicator.py
      ../test_tacpad_indicator.py
    ];
  };

  nativeBuildInputs = [
    python3
    makeWrapper
  ];

  doCheck = true;

  checkPhase = ''
    runHook preCheck
    python3 -m unittest discover -v
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall

    install -d "$out/libexec/tacpad" "$out/bin"
    install -m 0644 \
      layout.json \
      tacpad.py \
      tacpad_probe.py \
      tacpad_hid_indicator.py \
      tacpad_indicator.py \
      "$out/libexec/tacpad/"

    for entry in \
      "tacpad:tacpad.py" \
      "tacpad-probe:tacpad_probe.py" \
      "tacpad-hid-indicator:tacpad_hid_indicator.py" \
      "tacpad-indicator:tacpad_indicator.py"
    do
      bin="''${entry%%:*}"
      script="''${entry#*:}"
      makeWrapper "${python3}/bin/python3" "$out/bin/$bin" \
        --add-flags "$out/libexec/tacpad/$script"
    done

    runHook postInstall
  '';

  meta = {
    description = "Software NumberPad daemon for ASUS ASUP1411 (093A:200B) touchpads";
    homepage = "https://github.com/rugbedbugg/TacPad";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
    mainProgram = "tacpad";
  };
}
