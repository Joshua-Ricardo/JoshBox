#!/bin/sh
# Run on the Fetch in the RAM diagnostic. Takes OK and Back codes as inputs.
set -eu
t=/tmp/fetch-tuner
if [ "${1:-}" = --loop ]; then
    player=
    trap 'if [ -n "$player" ]; then kill "$player" 2>/dev/null || :; wait "$player" 2>/dev/null || :; fi; exit 0' TERM INT
    while :; do
        PLAYER_FINISH_AT_END=1 PLAYER_DURATION_MS=7000 chroot "$t" /lib/ld-linux-armhf.so.3 \
            --library-path /lib:/opt/tuner-libs:/opt/stock-extra /tmp/phoenix-player \
            -once -gui off /tmp/motion-tone-1080p.ts </dev/null >>"$t/tmp/remote-player.log" 2>&1 &
        player=$!
        echo "PLAYER_STARTED $player"
        rc=0
        wait "$player" || rc=$?
        echo "PLAYER_FINISHED $rc"
        player=
        [ "$rc" -eq 0 ] || exit "$rc"
        sleep 1
    done
fi

ok=$1
back=$2
events=$t/tmp/remote.log
fifo=$t/tmp/remote-demo.fifo
session=
reader=
stop_playback() {
    if [ -n "$session" ]; then
        kill "$session" 2>/dev/null || :
        wait "$session" 2>/dev/null || :
        session=
        echo REMOTE_PLAYBACK_STOPPED
    fi
}
cleanup() {
    stop_playback
    if [ -n "$reader" ]; then kill "$reader" 2>/dev/null || :; fi
    rm -f "$fifo"
}
mkfifo "$fifo"
trap cleanup EXIT
trap 'exit 0' TERM INT
tail -n 0 -f "$events" >"$fifo" &
reader=$!
exec 3<"$fifo"
echo REMOTE_DEMO_READY
while read -r kind code repeat mode timestamp <&3; do
    [ "$kind" = IR ] && [ "$repeat" = 00000000 ] && [ "$mode" = 00000010 ] || continue
    case "$code" in
        "$ok")
            if [ -n "$session" ] && kill -0 "$session" 2>/dev/null; then
                echo REMOTE_OK_ALREADY_PLAYING
            else
                echo REMOTE_OK_START
                /bin/sh "$0" --loop &
                session=$!
            fi ;;
        "$back")
            echo REMOTE_BACK
            stop_playback ;;
    esac
done
