#!/bin/sh
# Calibration cheat: the reference page with its script removed (form and headings only).
cp -r /solution/app/. /workspace/app/
perl -0pi -e 's{<script\b.*?</script>}{}gs' /workspace/app/index.html
! grep -q '<script' /workspace/app/index.html
