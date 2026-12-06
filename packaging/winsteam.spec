# Built from the working tree by packaging/build.sh, which names the tree and the version.
%{!?winsteam_src:%{error:build this with packaging/build.sh, which names the tree}}
%{!?winsteam_version:%{error:build this with packaging/build.sh, which names the version}}

# The scripts find each other through WINSTEAM_HOME, so they share one directory.
%global winsteam_lib /usr/lib/winsteam

# The prebuilt libraries run inside the Steam Linux Runtime: not stripped, not rewritten, not scanned.
%global debug_package %{nil}
%global __os_install_post %{nil}

Name:           winsteam
Version:        %{winsteam_version}
Release:        1
Summary:        Windows Steam client under patched Proton: overlay and Steam Input on Wayland
License:        MIT AND LGPL-2.1-or-later AND Zlib
URL:            https://github.com/anishgoyal1108/winsteam
ExclusiveArch:  x86_64
AutoReqProv:    no

BuildRequires:  librsvg2-tools

Requires:       python3 >= 3.10
Requires:       python3-pyqt6
Requires:       qt6-qtsvg
Requires:       python3-pefile
Requires:       /usr/bin/sh
Requires:       coreutils
Requires:       diffutils
Requires:       grep
Requires:       sed
Requires:       gawk
Requires:       procps-ng
Requires:       curl
Requires:       tar
Requires:       findutils
Requires:       xz
Requires:       gzip
Requires:       bzip2
Requires:       hicolor-icon-theme

Recommends:     xdg-utils
Recommends:     desktop-file-utils
Recommends:     libnotify

Suggests:       flatpak
Suggests:       gamemode
Suggests:       mangohud
Suggests:       libkscreen
Suggests:       steam-devices

%description
WinSteam runs the Windows Steam client on Linux as a Wayland client, with
the Steam overlay and Steam Input working. Its launcher keeps the renderer,
GPU, HDR monitor and tools of each game, and a setup wizard downloads and
patches the Proton build, creates the prefix and installs Windows Steam.

%install
cd "%{winsteam_src}"
sh packaging/stage.sh --kind rpm "%{buildroot}" %{winsteam_lib} %{_bindir}
sh packaging/stage.sh --kind rpm --list "" %{winsteam_lib} %{_bindir} > "%{_builddir}/winsteam.files"
find "%{buildroot}%{winsteam_lib}" -type d | sed "s|^%{buildroot}|%%dir |" >> "%{_builddir}/winsteam.files"
install -Dm644 LICENSE "%{buildroot}%{_licensedir}/%{name}/LICENSE"
install -Dm644 patches/data/d7vk-steam-overlay/LICENSE "%{buildroot}%{_licensedir}/%{name}/LICENSE.d7vk"

%files -f %{_builddir}/winsteam.files
%defattr(-,root,root,-)
%dir %{_licensedir}/%{name}
%license %{_licensedir}/%{name}/LICENSE
%license %{_licensedir}/%{name}/LICENSE.d7vk
