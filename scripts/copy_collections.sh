#!/bin/bash
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
. "${SCRIPT_DIR}/plexadm-env.sh"

date; time "$PLEXADM" collection copy '01: Activity: Triple Anal' '01: Activity: Double Anal'
date; time "$PLEXADM" collection copy '01: Activity: Triple Anal' '01: Composition: Gangbang'
date; time "$PLEXADM" collection copy '01: Activity: Double Anal' '01: Activity: Anal'
date; time "$PLEXADM" collection copy "01: Activity: Completely Throated" '01: Activity: Deepthroat'
date; time "$PLEXADM" collection copy '01: Activity: Deepthroat' '01: Activity: Blowjob'
date; time "$PLEXADM" collection copy '01: Activity: Facefuck' '01: Activity: Blowjob'
date; time "$PLEXADM" collection copy '01: Activity: Double Anal' '01: Activity: Double Penetration'
# FF Only and FFF+ go into Female Only first, so the Lesbian copy from Female Only sees them.
date; time "$PLEXADM" collection copy '01: Composition: FFF+' '01: Composition: Female Only'
date; time "$PLEXADM" collection copy '01: Composition: FF Only' '01: Composition: Female Only'
date; time "$PLEXADM" collection copy '01: Composition: FF Only' '01: Activity: Lesbian'
date; time "$PLEXADM" collection copy '01: Composition: FFF+' '01: Activity: Lesbian'
date; time "$PLEXADM" collection copy '01: Composition: Female Only' '01: Activity: Lesbian'
date; time "$PLEXADM" collection copy '01: Composition: FFFM' '01: Composition: Orgy'
date; time "$PLEXADM" collection copy '01: Composition: Gangbang' '01: Composition: Orgy'
date; time "$PLEXADM" collection copy '01: Composition: Reverse Gangbang' '01: Composition: Orgy'
date; time "$PLEXADM" collection copy '01: Activity: 69' '01: Activity: Pussy Eating'
date; time "$PLEXADM" collection copy '01: Prop: Butt Plug' '01: Prop: Sex Toys'
date; time "$PLEXADM" collection copy '01: Prop: Strap On' '01: Prop: Sex Toys'
date; time "$PLEXADM" collection copy '01: Prop: Fuck Machine' '01: Prop: Sex Toys'
date; time "$PLEXADM" collection copy '01: Attributes: Porcelain Skin' '01: Attributes: Pale Skin'

# Angels Love writers are the women only, and every scene adds one man. A video with fewer than two
# writers is bad data: stop here (mass_process.sh stops too) so that the error naming it is the last
# thing in the output - hence no `time`, which would print after it.
date; "$PLEXADM" collection add-studio-headcount 'Angels Love' || exit 1
date; time "$PLEXADM" collection copy-studio 'Sensual Love' '01: Activity: Lesbian'
date; time "$PLEXADM" collection copy-studio 'Sensual Love' '01: Composition: Female Only'
date; time "$PLEXADM" collection copy-studio 'Slayed' '01: Activity: Lesbian'
date; time "$PLEXADM" collection copy-studio 'Slayed' '01: Composition: Female Only'
date; time "$PLEXADM" collection copy-studio 'Tushy' '01: Activity: Anal'
date; time "$PLEXADM" collection copy-studio 'Tushy Raw' '01: Activity: Anal'

# Only the step above stops mass_process.sh; an earlier command's failure is in the output as usual.
exit 0
