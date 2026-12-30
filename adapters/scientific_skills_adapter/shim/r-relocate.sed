# adapters/scientific_skills_adapter/shim/r-relocate.sed
# Purpose: Makes conda-forge's R start from wherever it is: its start script and settings name
#   the folder it was built in, which only Conda's own installer rewrites. The script's folders
#   are taken from its own place instead, and the programs of the build computer (sed, bzip2,
#   texi2dvi) are this one's, by name.
# Used by: adapters/scientific_skills_adapter/manifest.yaml (install.builds, "R 4.5.3's start
#   script"), on bin/R, etc/Renviron and etc/ldpaths of the installed R.
s|^R_HOME_DIR=/.*$|R_HOME_DIR=$(CDPATH= cd -- "$(dirname -- "$(readlink -f -- "$0")")/.." \&\& pwd)|
s|^R_\([A-Z]*\)_DIR=/[^ ]*/lib/R/\([a-z]*\)$|R_\1_DIR=${R_HOME_DIR}/\2|
s|/home/conda/feedstock_root/[^ "'}]*/bin/||g
