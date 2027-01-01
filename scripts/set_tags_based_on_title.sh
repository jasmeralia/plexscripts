#!/bin/bash
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
. "${SCRIPT_DIR}/plexadm-env.sh"
"$PLEXADM" collection add-search "01: Activity: Anal" "Anal" 'butt fuck' sodomy sodomiz
"$PLEXADM" collection add-search "01: Theme: Blackmail" "blackmail"
"$PLEXADM" collection add-search "01: Activity: Blowjob" " BJ " ' Blow ' ' oral ' choked 'face fuck' facefuck gag throat
"$PLEXADM" collection add-search "01: Prop: Butt Plug" " Plug " ' buttplug '
"$PLEXADM" collection add-search "01: Theme: Cheating" "cheating"
"$PLEXADM" collection add-search "01: Activity: Deepthroat" "Face fuck" throat
"$PLEXADM" collection add-search "01: Activity: Double Anal" "Double Anal"
"$PLEXADM" collection add-search "01: Activity: Double Penetration" " DP " ' Double Penetration '
"$PLEXADM" collection add-search "01: Cumshot: Facial" "facial"
"$PLEXADM" collection add-search "01: Theme: Fauxcest" "daddy" 'step brother' 'step dad' 'step daughter' 'step mom' 'step sis' step-brother step-dad step-daughter step-mom step-sis stepbrother stepdad stepdaughter stepmom stepsis
"$PLEXADM" collection add-search "01: Activity: Fingering" "finger"
"$PLEXADM" collection add-search "01: Prop: Fuck Machine" "fuck machine" fuckmachine jessky
"$PLEXADM" collection add-search "01: Theme: GFE" "gfe" 'girlfriend experience'
"$PLEXADM" collection add-search "01: Theme: Goth" "goth"
"$PLEXADM" collection add-search "01: Prop: Hot Wax" " wax "
"$PLEXADM" collection add-search "01: Theme: Interview" " Interview"
"$PLEXADM" collection add-search "01: Prop: Latex" "latex"
"$PLEXADM" collection add-search "01: Activity: Lesbian" " gg " Lesbian
"$PLEXADM" collection add-search "01: Theme: Live Stream" "club show" 'cum show' cumshow 'live stream' livestream 'public show'
"$PLEXADM" collection add-search "01: Composition: Orgy" " Orgies " Orgy
"$PLEXADM" collection add-search "01: Prop: Oil" " Oil " ' Oiled ' ' Oily ' ' Oiling '
"$PLEXADM" collection add-search "01: Prop: Sex Toys" "Vibrator" 'bj tease' dildo 'fuck machine' fuckmachine hitachi jessky strap toy
# Excludes every other composition tag: a title match for "herself"/"myself" is not reliable
# enough to override a video already confidently tagged as multi-performer content. Prefix-based
# so newly added "01: Composition:" collections are covered automatically. Lesbian is an activity
# outside that prefix, so it is excluded by name.
"$PLEXADM" collection add-search "01: Composition: Solo" "herself" "myself" --exclude-collection-prefix "01: Composition:" --exclude-collection "01: Activity: Lesbian"
"$PLEXADM" collection add-search "01: Prop: Strap On" "strap"
"$PLEXADM" collection add-search "01: Theme: Teacher/Student" "Teacher"
"$PLEXADM" collection add-search "01: Prop: Water" "shower"
"$PLEXADM" collection add-search "01: Cumshot: Throatpie" "throatpie"
"$PLEXADM" collection add-search "01: Hair: Blonde" "blond"
"$PLEXADM" collection add-search "01: Hair: Brunette" "brunette"
"$PLEXADM" collection add-search "01: Hair: Red" "Red head" Redhead
