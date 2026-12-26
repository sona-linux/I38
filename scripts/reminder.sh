#!/usr/bin/env bash

# This file is part of I38.
                                                                                                                                                                          
# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
                                                                                                                                                                          
# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.
                                                                                                                                                                          
# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.

# reminder.sh             Open the reminder tool.
# reminder.sh TEXT        Announce a reminder. remind runs this.
# reminder.sh --next      Print today's next reminder, for the panel.
# reminder.sh --missed    Announce today's reminders that came due while I38 was not running.

remindersFile="${HOME}/.reminders"
snoozeSeconds="${I38_SNOOZE_SECONDS:-600}"
# Announced reminders, one "date epoch id" line each. Only today's lines are kept.
seenFile="${XDG_STATE_HOME:-$HOME/.local/state}/I38/reminders-seen"

error() {
        yad --form --selectable-labels --title "I38 - Reminder Error" --field="${*}":lbl --button="Close!gtk-ok":0
}

message() {
        yad --form --selectable-labels --title "I38 - Reminder" --field="${*}":lbl --button="Close!gtk-ok":0
}


# Reminders made by older versions have "REPEAT daily MSG" and similar at the start of
# their text. remind does not know REPEAT, so it treated it as part of the message.
clean_text() {
    sed -E 's/(^|[[:space:]])REPEAT (daily|weekly|monthly) MSG /\1/'
}

# Give each reminder its own notification number, so an alert replaces its own early
# warning but not other reminders.
notification_id() {
    local checksum=""
    checksum="$(printf '%s' "$1" | cksum)"
    echo $(( (${checksum%% *} & 0x3fffffff) | 0x40000000 ))
}

# Print "minutes-after-midnight text" for each of today's reminders that has a time.
today_timed() {
    [[ -r "$remindersFile" ]] || return
    remind -s+1 -b2 "$remindersFile" 2> /dev/null | \
        awk -v today="$(date '+%Y/%m/%d')" '$1 == today && $5 ~ /^[0-9]+$/ {
            time = $5
            sub(/^([^ ]+ +){5}/, "")
            print time, $0
        }' | clean_text | sort -n
}

minutes_now() {
    local clock=""
    clock="$(date '+%H %M')"
    echo $(( 10#${clock% *} * 60 + 10#${clock#* } ))
}

mark_seen() {
    local today=""
    today="$(date '+%F')"
    mkdir -p "${seenFile%/*}"
    (
        flock 8
        if [[ -s "$seenFile" ]] && grep -qv "^${today} " "$seenFile"; then
            sed -i "/^${today} /!d" "$seenFile"
        fi
        echo "${today} $(date '+%s') $1" >> "$seenFile"
    ) 8> "${seenFile}.lock"
}

# A new daily reminder for a time earlier today was not missed.
mark_past_seen() {
    local now="" minutes="" text=""
    now="$(minutes_now)"
    while read -r minutes text; do
        [[ $minutes -le $now ]] && mark_seen "$(notification_id "$text")"
    done < <(today_timed)
}

announce_missed() {
    local now="" minutes="" text="" midnight="" today=""
    # Without a record from an earlier run there is no way to tell what was missed.
    if [[ ! -e "$seenFile" ]]; then
        mkdir -p "${seenFile%/*}"
        touch "$seenFile"
        mark_past_seen
        return
    fi
    now="$(minutes_now)"
    today="$(date '+%F')"
    midnight="$(date -d "$today 00:00" '+%s')"
    while IFS= read -r text; do
        announce "$text" "Missed reminder: " &
    done < <(
        while read -r minutes text; do
            printf '%s %s %s\n' "$minutes" "$(notification_id "$text")" "$text"
        done < <(today_timed) | awk -v today="$today" -v midnight="$midnight" -v now="$now" '
            FILENAME == ARGV[1] {
                if ($1 == today) {
                    seen[$3] = 1
                    deliveryTime[++deliveries] = $2
                    deliveryId[deliveries] = $3
                }
                next
            }
            {
                due[++reminders] = $1
                id[reminders] = $2
                scheduled[$2] = 1
                sub(/^[^ ]+ +[^ ]+ +/, "")
                text[reminders] = $0
            }
            END {
                # Custom messages can render differently when delivered. Use the
                # time only for an unmatched delivery with one possible reminder.
                for (delivery = 1; delivery <= deliveries; delivery++) {
                    if (deliveryId[delivery] in scheduled) continue
                    possible = 0
                    for (i = 1; i <= reminders; i++) {
                        deadline = midnight + due[i] * 60
                        if (deliveryTime[delivery] >= deadline - 60 && deliveryTime[delivery] <= deadline + 120) {
                            possible++
                            matchIndex = i
                        }
                    }
                    if (possible == 1) seen[id[matchIndex]] = 1
                }
                for (i = 1; i <= reminders; i++) {
                    if (due[i] < now && !(id[i] in seen)) print text[i]
                }
            }' "$seenFile" -
    )
    wait
}

next_reminder() {
    local now="" minutes="" text=""
    now="$(minutes_now)"
    while read -r minutes text; do
        if [[ $minutes -ge $now ]]; then
            echo "Next reminder: ${text%.}"
            return
        fi
    done < <(today_timed)
}

announce() {
    local text="" prefix="${2:-}" id="" url="" notification="" action="" tokenFile=""
    text="$(echo "$1" | clean_text)"
    id="$(notification_id "$text")"
    mark_seen "$id"
    sox -ndqV0 synth .1 tri 600 norm -9 pad .05 repeat &> /dev/null
    notification="${prefix}${text}"
    if [[ "$text" =~ https?://[^[:space:]]+ ]]; then
        url="${BASH_REMATCH[0]%[.?!]}"
        if command -v xclip &> /dev/null; then
            echo -n "$url" | xclip -selection clipboard &> /dev/null
            notification+=" The URL has been copied to the clipboard."
        fi
    fi
    # A timeout of 0 keeps the reminder in the Notifications tab until it is dismissed.
    local options=(-t 0 -r "$id")
    if ! notify-send --help 2> /dev/null | grep -q -- --action; then
        notify-send "${options[@]}" -- "$notification"
        return
    fi
    # notify-send waits for an answer. When this reminder is announced again, the earlier
    # notify-send hears the same answer, so only the newest one may act on it.
    tokenFile="${seenFile%/*}/reminder-${id}"
    echo "$BASHPID" > "$tokenFile"
    action="$(notify-send "${options[@]}" -A "snooze=Snooze $((snoozeSeconds / 60)) minutes" -- "$notification")"
    [[ "$(cat "$tokenFile" 2> /dev/null)" == "$BASHPID" ]] || return
    rm -f "$tokenFile"
    if [[ "$action" == "snooze" ]]; then
        sleep "$snoozeSeconds"
        announce "$text"
    fi
}

# remind expands % and [ in messages, so typed text must have them escaped.
escape_text() {
    local text="$1"
    text="${text//%/%%}"
    echo "${text//\[/[\"[\"]}"
}

unescape_text() {
    local text="$1"
    text="${text//\[\"[\"\]/[}"
    echo "${text//%%/%}"
}

# Add an entry, with an optional comment on the line before it.
save_reminder() {
    local entry="$1" comment="$2"
    comment="${comment#"${comment%%[!#[:space:]]*}"}"
    # Do not join onto a last line that has no newline.
    if [[ -s "$remindersFile" && -n "$(tail -c1 "$remindersFile")" ]]; then
        echo >> "$remindersFile"
    fi
    if { [[ -z "$comment" ]] || echo "# ${comment}"; echo "$entry"; } >> "$remindersFile"; then
        mark_past_seen
        message "Reminder added."
    else
        error "Something went wrong. The reminder was not added."
    fi
}

# Show a form and put its answers, one for each field, in the reminder array.
reminder_form() {
    local info=""
    info="$(yad --form --selectable-labels --separator=$'\n' "$@" \
        --button="Cancel!gtk-cancel:1" \
        --button="Create Reminder!gtk-ok:0")" || return 1
    mapfile -t reminder <<< "$info"
}

# Turn an hour, minute and AM or PM into the time remind expects.
reminder_time() {
    printf '%02d:%02d%s' "$((10#${1%%[.,]*}))" "$((10#${2%%[.,]*}))" "$3"
}

add_reminder() {
    local reminder=() date="" time="" due=""
    reminder_form --title "I38 - New Reminder" \
        --field="Comment for ~/.reminders file":lbl "" \
        --field="Reminder Comment" "Added by I38" \
        --field="Enter date in yyyy-mm-dd format:":lbl "" \
        --field="Date" "$(date '+%Y-%m-%d')" \
        --field="Reminder text:":lbl "" \
        --field="Reminder" "" \
        --field="Select Hour:":num '1!1..12' \
        --field="Select Minute:":num '0!0..59' \
        --field="Select AM or PM":cb 'AM!PM' || return
    if [[ ! "${reminder[3]}" =~ ^[2-9][0-9]{3}-[0-9]{2}-[0-9]{2}$ ]] || \
        ! date="$(LC_ALL=C date -d "${reminder[3]}" '+%b %d %Y' 2> /dev/null)"; then
        error "Invalid date given, addition canceled."
        return
    fi
    if [[ ${#reminder[5]} -lt 3 ]]; then
        error "No reminder text given, addition canceled."
        return
    fi
    time="$(reminder_time "${reminder[6]}" "${reminder[7]}" "${reminder[8]}")"
    due="$(date -d "${reminder[3]} ${time}" '+%s')"
    if [[ $due -le $(date '+%s') ]]; then
        error "That date and time has already passed, addition canceled."
        return
    fi
    save_reminder "REM ${date} AT ${time} +5 MSG $(escape_text "${reminder[5]}") %2." "${reminder[1]}"
}


add_custom_reminder() {
    local reminder=()
    reminder_form --title "I38 - New Custom Reminder" \
        --field="Comment for ~/.reminders file":lbl "" \
        --field="Reminder Comment" "" \
        --field="Reminder entry. Remember for notifications, it must contain the +5 after the time and the %2. at the end of the MSG.":lbl "" \
        --field="Reminder" "REM  at  +5 MSG  %2." || return
    if [[ -z "${reminder[3]}" || "${reminder[3]}" == "REM  at  +5 MSG  %2." ]]; then
        error "No reminder text entered, No action taken."
        return
    fi
    save_reminder "${reminder[3]}" "${reminder[1]}"
}


add_daily_reminder() {
    local reminder=()
    reminder_form --title "I38 - New Daily Reminder" \
        --field="Reminder Text" "" \
        --field="Select Hour:":num '1!1..12' \
        --field="Select Minute:":num '0!0..59' \
        --field="Select AM or PM":cb 'AM!PM' || return
    if [[ ${#reminder[0]} -lt 3 ]]; then
        error "No reminder text given, addition canceled."
        return
    fi
    save_reminder "REM AT $(reminder_time "${reminder[@]:1:3}") +5 MSG $(escape_text "${reminder[0]}") %2." "Added by I38."
}


add_monthly_reminder() {
    local reminder=() day=""
    reminder_form --title "I38 - New Monthly Reminder" \
        --field="For dates over 28, some months may be skipped. If you want to be sure of the last day of the month, check the last day of month box.":lbl "" \
        --field="Reminder Text" "" \
        --field="Select Date:":num '1!1..31' \
        --field="Select Hour:":num '1!1..12' \
        --field="Select Minute:":num '0!0..59' \
        --field="Select AM or PM":cb 'AM!PM' \
        --field="Last day of month":chk "FALSE" || return
    if [[ ${#reminder[1]} -lt 3 ]]; then
        error "No reminder text given, addition canceled."
        return
    fi
    day="${reminder[2]%%[.,]*}"
    # One day before the first of a month is the last day of the month before it.
    [[ "${reminder[6]}" == "TRUE" ]] && day="1 -1"
    save_reminder "REM ${day} AT $(reminder_time "${reminder[@]:3:3}") +5 MSG $(escape_text "${reminder[1]}") %2." "Added by I38."
}


add_weekly_reminder() {
    local reminder=() days="" i=0
    local dayNames=(Sun Mon Tue Wed Thu Fri Sat)
    reminder_form --title "I38 - New Weekly Reminder" \
        --field="Reminder Text" "" \
        --field="Select Days":lbl "" \
        --field="Sunday":chk "FALSE" \
        --field="Monday":chk "FALSE" \
        --field="Tuesday":chk "FALSE" \
        --field="Wednesday":chk "FALSE" \
        --field="Thursday":chk "FALSE" \
        --field="Friday":chk "FALSE" \
        --field="Saturday":chk "FALSE" \
        --field="Select Hour:":num '1!1..12' \
        --field="Select Minute:":num '0!0..59' \
        --field="Select AM or PM":cb 'AM!PM' || return
    if [[ ${#reminder[0]} -lt 3 ]]; then
        error "No reminder text given, addition canceled."
        return
    fi
    for i in "${!dayNames[@]}"; do
        [[ "${reminder[i + 2]}" == "TRUE" ]] && days+="${dayNames[i]} "
    done
    if [[ -z "$days" ]]; then
        error "No days were selected for the reminder. Nothing changed."
        return
    fi
    save_reminder "REM ${days}AT $(reminder_time "${reminder[@]:9:3}") +5 MSG $(escape_text "${reminder[0]}") %2." "Added by I38."
}


view_reminders() {
    local lines=() yadMenu=() selected="" text="" i=0
    if ! [[ -r "$remindersFile" ]]; then
        error "No reminders found."
        return
    fi
    mapfile -t lines < "$remindersFile"
    for i in "${!lines[@]}"; do
        [[ "${lines[i]}" =~ ^[[:space:]]*[Rr][Ee][Mm][[:space:]] ]] || continue
        text="${lines[i]}"
        text="$(echo "${text#*[Rr][Ee][Mm] }" | clean_text)"
        text="${text/MSG /}"
        # Remove the %2. that ends most lines, but accept any digit in case someone changed it.
        text="$(unescape_text "${text% %[[:digit:]].}")"
        yadMenu+=("$i" "$text")
    done
    if [[ ${#yadMenu[@]} -eq 0 ]]; then
        error "No reminders found."
        return
    fi
    selected="$(yad --list --no-markup --title "I38 - Reminders" --text "Current reminders:" \
        --separator="" --column "Line" --column "Reminder" --hide-column 1 --print-column 1 --search-column 2 \
        "${yadMenu[@]}" \
        --button="Close!gtk-ok:1" --button="Delete!gtk-delete:0" --response=1)" || return
    [[ "$selected" =~ ^[0-9]+$ ]] || return
    # Read the file again, in case something else changed it while the list was open.
    text="${lines[selected]}"
    mapfile -t lines < "$remindersFile"
    if [[ "${lines[selected]}" != "$text" ]]; then
        error "The reminders file changed. Nothing was deleted."
        return
    fi
    # Delete the reminder, any lines it continues onto, and a comment just before it.
    i=$selected
    while [[ "${lines[i]}" == *\\ && $((i + 1)) -lt ${#lines[@]} ]]; do
        unset "lines[$i]"
        ((i++))
    done
    unset "lines[$i]"
    if [[ $selected -gt 0 && "${lines[selected - 1]:0:1}" == "#" ]]; then
        unset "lines[$((selected - 1))]"
    fi
    if { [[ ${#lines[@]} -eq 0 ]] || printf '%s\n' "${lines[@]}"; } > "$remindersFile"; then
        message "Reminder deleted."
    else
        error "Something went wrong. The reminder was not deleted."
    fi
}


view_today() {
    local lines=()
    if ! [[ -r "$remindersFile" ]]; then
        error "No reminders found."
        return
    fi
    mapfile -t lines < <(remind -q "$remindersFile" 2> /dev/null | clean_text | grep -v '^[[:space:]]*$')
    yad --list --no-markup --title "I38 - Reminders" --text "Today's reminders:" \
        --column "Reminder" "${lines[@]}" \
        --button="Close!gtk-ok:0"
}


if ! command -v remind &> /dev/null ; then
    error "Please install remind and notify-send for reminder notifications. Run i38.sh to regenerate your i3 config after the needed components are installed."
    exit 1
fi

case "${1:-}" in
    "") ;;
    --next) next_reminder; exit 0 ;;
    --missed) announce_missed; exit 0 ;;
    *) announce "$*"; exit 0 ;;
esac

while : ; do
    yad --title "I38 - Reminders" --form \
        --button="_View Today's Reminders!gtk-info":3 \
        --button="_View All Reminders!gtk-info":4 \
        --button="_Add Reminder!gtk-edit":0 \
        --button="_Add Daily Reminder!gtk-edit":2 \
        --button="_Add Weekly Reminder!gtk-edit":5 \
        --button="Add Monthly Reminder!gtk-edit":6 \
        --button="Add Custom Reminder!gtk-edit":7 \
        --button="Close!gtk-cancel":1 \
        --separator=""
    yadResult=$?
                                                                                                                                                                          
    case $yadResult in
        0)
            # Single reminder
            add_reminder
            ;;
        1|252)
            # Handle "Close" button click and escape.
            exit 0
            ;;
        2)
            # Handle "Add Daily Reminder" button click
            add_daily_reminder
            ;;
        3)
            # View today's reminders
            view_today
        ;;
        4)
            # View reminders
            view_reminders
        ;;
        5)
            # Handle "Add Weekly Reminder" button click
            add_weekly_reminder
            ;;
        6)
            # Handle "Add Monthly Reminder" button click
            add_monthly_reminder
            ;;
        7)
            # Handle "Add Custom Reminder" button click
            add_custom_reminder
            ;;
    esac
done
