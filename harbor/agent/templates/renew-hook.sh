#!/bin/sh
# Installed by Harbor. certbot runs deploy hooks after any renewal; only Harbor's certificates reload here.
case "$RENEWED_LINEAGE" in
    */harbor-*) ;;
    *) exit 0 ;;
esac
# Pilot's lock: opened read-only and never created, then held while nginx is tested and reloaded.
if [ -e "{{lock_path}}" ]; then
    exec 9<"{{lock_path}}"
    flock 9
fi
{{nginx}} -t && systemctl reload nginx
