# Host state fingerprint for the L1 guard proof (unit 09); read-only, run with sudo through ansible -m shell -b.
# Covers what a playbook usually changes: files, directories and links under /etc, users and groups, packages, unit
# files, cron.
# Docker containers and images are left out: benchmark queues create and remove them all the time.
set -u
echo "## etc"; find /etc -xdev -type f ! -path /etc/ld.so.cache ! -name 'resolv.conf' ! -name 'adjtime' -print0 | sort -z | xargs -0 sha256sum
echo "## links"; find /etc -xdev -type l -printf '%p -> %l\n' | sort
echo "## dirs"; find /etc -xdev -type d | sort
echo "## passwd"; getent passwd; echo "## group"; getent group
echo "## packages"; dpkg-query -W -f '${Package} ${Version} ${Status}\n'
echo "## units"; systemctl list-unit-files --no-legend --no-pager | sort
echo "## cron"; ls -la /var/spool/cron/crontabs 2>/dev/null | awk '{print $1, $3, $5, $NF}'
