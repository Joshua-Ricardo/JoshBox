#!/bin/sh
# Controller for the disposable Phoenix RAM runtime.
set -eu
t=/tmp/fetch-tuner
runtime=$t/tmp
mode=${1:-menu}
case "$mode" in baseline|menu) ;; *) exit 64 ;; esac
selected=1
kind=menu
player=
watcher=
reader=
launch=0
received=-

stamp() {
    read -r uptime rest </proc/uptime
    printf '%s %s\n' "$uptime" "$*"
}
stop_player() {
    if [ -n "$watcher" ]; then
        kill "$watcher" 2>/dev/null || :
        wait "$watcher" 2>/dev/null || :
        watcher=
    fi
    if [ -n "$player" ]; then
        kill "$player" 2>/dev/null || :
        wait "$player" 2>/dev/null || :
        player=
    fi
}
show() {
    next=$1
    file=$2
    stop_player
    kind=$next
    launch=$((launch + 1))
    rm -f "$runtime/player-status"
    (
        if [ "$kind" = menu ]; then
            export PLAYER_PAUSE_AFTER_START=1
        else
            export PLAYER_FINISH_AT_END=1 PLAYER_DURATION_MS=7000
        fi
        set -- chroot "$t" /lib/ld-linux-armhf.so.3 --library-path \
            /lib:/opt/tuner-libs:/opt/stock-extra /tmp/phoenix-player \
            -once -gui off "/tmp/$file"
        if [ "$mode:$kind" != menu:recording ]; then
            stamp "PLAYER_EXEC $launch $kind $selected"
            exec "$@"
        fi
        child=
        trap 'if [ -n "$child" ]; then kill "$child" 2>/dev/null || :; wait "$child" 2>/dev/null || :; fi; exit 0' TERM INT
        stamp "PLAYER_EXEC $launch $kind $selected"
        while :; do
            "$@" &
            child=$!
            wait "$child"
            child=
            sleep .2
        done
    ) </dev/null >>"$runtime/browser-player.log" 2>&1 &
    player=$!
    (
        attempt=0
        while kill -0 "$player" 2>/dev/null && [ "$attempt" -lt 160 ]; do
            if [ -s "$runtime/player-status" ]; then
                read -r status <"$runtime/player-status"
                case "$status" in
                    *' BYTES=0 '* ) ;;
                    *) stamp "PLAYER_FIRST_DATA_STATUS $launch $kind $selected $status"; exit 0 ;;
                esac
            fi
            sleep .05
            attempt=$((attempt + 1))
        done
        stamp "PLAYER_NO_DATA_STATUS $launch $kind $selected"
    ) &
    watcher=$!
    stamp "PLAYER_STARTED $launch $kind $selected $player IR_BOOTTIME_HEX=$received"
}
cleanup() {
    stop_player
    if [ -n "$reader" ]; then kill "$reader" 2>/dev/null || :; fi
}
trap cleanup EXIT
trap 'exit 0' TERM INT
if [ "$mode" = baseline ]; then
    fifo=$runtime/browser-baseline.fifo
    mkfifo "$fifo"
    tail -n 0 -f "$runtime/remote-timed.log" >"$fifo" &
    reader=$!
    exec 3<"$fifo"
    # Unlink after opening. File descriptors retain the running pipe.
    rm -f "$fifo"
    kind=idle
else
    exec 3<"$runtime/browser-events.fifo"
    show menu "recording-menu-$selected.ts"
fi
stamp "BROWSER_READY $mode"
while read -r record code repeat protocol received <&3; do
    [ "$record" = IR ] && [ "$repeat" = 00000000 ] && [ "$protocol" = 00000010 ] || continue
    stamp "CONTROL $mode $kind $selected $code IR_BOOTTIME_HEX=$received"
    case "$kind:$code" in
        menu:3dc24664)
            [ "$selected" -ne 1 ] || continue
            selected=1
            show menu "recording-menu-$selected.ts" ;;
        menu:3bc44664)
            [ "$selected" -ne 2 ] || continue
            selected=2
            show menu "recording-menu-$selected.ts" ;;
        menu:2ad54664|menu:25da4664)
            # The poster player receives the same IR events as the controller.
            show menu "recording-menu-$selected.ts" ;;
        menu:c7384664|idle:c7384664)
            if [ "$mode" = baseline ]; then
                show recording motion-tone-1080p.ts
            else
                show recording "recording-$selected.ts"
            fi ;;
        recording:2ad54664)
            if [ "$mode" = baseline ]; then
                stop_player
                kind=idle
            else
                show menu "recording-menu-$selected.ts"
            fi
            stamp "BACK_RESTORED $mode $selected" ;;
    esac
done
