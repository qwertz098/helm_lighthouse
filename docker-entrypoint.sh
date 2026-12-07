#!/bin/sh
# Start of the container: root only for as long as it takes to hand the data
# folders to the user "app", then the app runs as that user.
#
# Volumes of older images were written by root. They are handed over here once
# (and again whenever something in them belongs to someone else, e.g. after a
# `docker exec -u root`), so an existing installation keeps working without a
# manual step.
set -e

if [ "$(id -u)" = "0" ]; then
    for dir in /data "$(dirname "${APP_CONFIG:-/data/config.yaml}")"; do
        [ -d "$dir" ] || continue
        case "$dir" in /|/app|/app/*|/usr|/usr/*|/etc|/etc/*) continue ;; esac
        if [ -n "$(find "$dir" -xdev ! -user app -print -quit 2>/dev/null)" ]; then
            echo "[start] handing $dir to user app"
            chown -R app:app "$dir"
        fi
    done
    exec setpriv --reuid=app --regid=app --init-groups --inh-caps=-all --bounding-set=-all "$@"
fi

# started with --user already: nothing to hand over
exec "$@"
