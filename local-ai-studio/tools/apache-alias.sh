#!/bin/sh
# Manage a Studio URL alias in the Apache document root as the SSH user.
# Settings come from the environment or from alias.conf next to this script:
#   STUDIO_PUBLIC_HOST=your-domain.example        (the public host name)
#   STUDIO_GATEWAY=https://studio-pc.local:18766  (the Windows relay, mcp_gateway.py)
#   STUDIO_DOCUMENT_ROOT=/var/www/html            (Apache document root)
set -eu

conf="$(dirname -- "$0")/alias.conf"
if [ -f "$conf" ]; then
    # shellcheck disable=SC1090
    . "$conf"
fi
: "${STUDIO_PUBLIC_HOST:?Set STUDIO_PUBLIC_HOST (or write it in alias.conf)}"
: "${STUDIO_GATEWAY:?Set STUDIO_GATEWAY (or write it in alias.conf)}"
: "${STUDIO_DOCUMENT_ROOT:?Set STUDIO_DOCUMENT_ROOT (or write it in alias.conf)}"
case "$STUDIO_PUBLIC_HOST" in
    *[!A-Za-z0-9.-]*|'') echo 'STUDIO_PUBLIC_HOST must be a plain host name.' >&2; exit 2 ;;
esac
case "$STUDIO_GATEWAY" in
    https://*) ;;
    *) echo 'STUDIO_GATEWAY must start with https://' >&2; exit 2 ;;
esac
case "$STUDIO_GATEWAY" in
    *[!A-Za-z0-9.:/-]*) echo 'STUDIO_GATEWAY must be https://host:port' >&2; exit 2 ;;
esac
host_pattern=$(printf '%s' "$STUDIO_PUBLIC_HOST" | sed 's/[.]/[.]/g')
gateway=${STUDIO_GATEWAY%/}

if [ "$#" -ne 2 ]; then
    echo 'Usage: apache-alias.sh add|remove URL_SEGMENT' >&2
    exit 2
fi
action=$1
alias=$2
case "$alias" in
    [a-z0-9]*) ;;
    *) echo 'Start the URL segment with a lowercase letter or digit.' >&2; exit 2 ;;
esac
case "$alias" in
    *[!a-z0-9-]*|local-ai-studio)
        echo 'Use lowercase letters, digits and hyphens in a new URL segment.' >&2
        exit 2 ;;
esac

directory="${STUDIO_DOCUMENT_ROOT%/}/$alias"
rules="$directory/.htaccess"
marker='# Local AI Studio managed alias'

case "$action" in
    add)
        umask 022
        mkdir -- "$directory"
        trap 'rm -f -- "$rules"; rmdir -- "$directory"' EXIT
        printf '%s\n' "$marker" "RequestHeader set X-LocalAI-Public-Prefix \"/$alias/\"" > "$rules"
        cat >> "$rules" <<APACHE
RewriteEngine On
RewriteCond %{HTTP_HOST} !^$host_pattern(:443)?\$ [NC]
RewriteRule ^ - [F,END]
RewriteRule ^\$ $gateway/local-ai-studio/ [P,END]
RewriteRule ^(mcp|dev|session|assets/tex-svg[.]js|api/[A-Za-z0-9_/-]+)\$ $gateway/local-ai-studio/\$1 [P,END]
APACHE
        trap - EXIT
        printf 'https://%s/%s/\n' "$STUDIO_PUBLIC_HOST" "$alias"
        ;;
    remove)
        if [ -L "$directory" ] || [ -L "$rules" ] || [ ! -f "$rules" ] ||
            [ "$(stat -c %u "$directory")" != "$(id -u)" ] ||
            [ "$(head -n 1 "$rules")" != "$marker" ] ||
            [ "$(find "$directory" -mindepth 1 -maxdepth 1 | wc -l)" -ne 1 ]; then
            echo 'Refusing to remove an unmanaged or modified directory.' >&2
            exit 1
        fi
        rm -- "$rules"
        rmdir -- "$directory"
        ;;
    *) echo 'Expected add or remove.' >&2; exit 2 ;;
esac
