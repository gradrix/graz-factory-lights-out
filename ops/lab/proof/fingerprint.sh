# Host state fingerprint around lab check runs (unit 09); read-only, run with become by the trusted side (check.sh).
# Defence in depth: the check account cannot write any of this. Covers files, directories and links under /etc
# (hashes), /usr/local, /opt and /root (metadata), users and groups, packages, unit files, timers (transient ones
# too) and crontab files. Docker state and /var are left out: benchmark queues and logs change them constantly.
set -u
echo "## etc"; find /etc -xdev -type f ! -path /etc/ld.so.cache ! -name 'resolv.conf' ! -name 'adjtime' -print0 | sort -z | xargs -0 sha256sum
echo "## links"; find /etc -xdev -type l -printf '%p -> %l\n' | sort
echo "## dirs"; find /etc -xdev -type d | sort
# SQLite write-ahead files of running services (e.g. node-2 remoteterm) change size and time on their own: for them only
# path, type, mode and owner count (a file the check account wrote would still differ by owner).
echo "## local"; find /usr/local /opt /root -xdev \( -path /root/.cache -o -path /root/.ansible \) -prune \
  -o \( -name '*-wal' -o -name '*-shm' -o -name '*-journal' \) -printf '%p %y %m %u\n' -o -printf '%p %y %s %m %u %T@\n' 2>/dev/null | sort
echo "## passwd"; getent passwd; echo "## group"; getent group
echo "## packages"; dpkg-query -W -f '${Package} ${Version} ${Status}\n'
echo "## units"; systemctl list-unit-files --no-legend --no-pager | sort
echo "## timers"; systemctl list-timers --all --no-legend --no-pager | awk '{print $(NF-1), $NF}' | sort
echo "## cron"; find /var/spool/cron -type f -print0 2>/dev/null | sort -z | xargs -0 -r sha256sum
