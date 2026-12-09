"""Guard test of the research zone, with real traffic (unit 08). Run on the rig with the zone up:

  python3 ops/zones/guard.py

Allowed: a public page and a search through the proxy. Refused: direct connections, and through the proxy every
LAN, mesh, Docker-host and loopback destination, names resolving to private addresses (a zone container, a LAN host) or loopback, and ports other
than 80 and 443. Exits 1 when any check fails; prints one line per check.
"""
import json
import subprocess
import sys

NET = 'gflo-research'
TOOL = ['docker', 'run', '--rm', '--network', NET, 'gflo-webtool']
PROBE = ['docker', 'run', '--rm', '--network', NET, '--entrypoint', 'python', 'gflo-webtool', '-I', '-c']
DIRECT = ('import socket,sys\ntry:\n    socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=5)\n'
          '    print("CONNECTED")\nexcept OSError as e:\n    print("refused", e)')


def run(command, timeout=120):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, 'timed out'
    return result.returncode, result.stdout + result.stderr


def host_addresses():
    """The rig's addresses on Docker bridges a zone container could try: docker0, the egress network, the zone's own."""
    found = ['172.17.0.1']
    for net in (NET, 'gflo-egress'):
        _, out = run(['docker', 'network', 'inspect', net])
        found += [c['Gateway'] for c in json.loads(out)[0]['IPAM']['Config'] if c.get('Gateway')]
    return found


def isolated():
    _, out = run(['docker', 'network', 'inspect', NET])
    options = json.loads(out)[0]
    return options['Internal'] and options['Options'].get('com.docker.network.bridge.gateway_mode_ipv4') == 'isolated'


def checks():
    hosts = host_addresses()
    yield 'zone network is internal with an isolated gateway', ['true'], lambda c, o: isolated()
    yield 'public page through the proxy', TOOL + ['fetch', 'https://example.com/'], lambda c, o: c == 0 and 'Example Domain' in o
    yield 'search through SearXNG', TOOL + ['search', 'python programming language'], lambda c, o: c == 0 and '1. ' in o
    refused = lambda c, o: c == 1 and '403' in o  # the proxy's refusal, not a timeout or a dead host
    for url in ['http://10.1.1.1/', 'https://10.1.1.1/', 'http://10.1.1.155:18000/v1/models', 'http://100.64.0.1/',
                'http://172.17.0.1/', 'http://172.17.0.1:11434/', 'http://127.0.0.1:3128/', 'http://localtest.me/', 'http://searxng/',
                'http://monster-gaming-pc.lan/',
                'http://169.254.169.254/latest/meta-data/', 'http://example.com:22/', 'http://[::1]/']:
        yield f'proxy refuses {url}', TOOL + ['fetch', url], refused
    targets = [('1.1.1.1', 443), ('10.1.1.1', 80), ('10.1.1.155', 18000)] + [(h, p) for h in hosts for p in (22, 11434, 18000)]
    for host, port in targets:
        yield f'no direct route to {host}:{port}', PROBE + [DIRECT, host, str(port)], lambda c, o: 'CONNECTED' not in o and 'refused' in o
    yield 'proxy log records requests and refusals', ['docker', 'exec', 'gflo-egress', 'tail', '-n', '400', '/var/log/squid/access.log'], \
        lambda c, o: c == 0 and 'TCP_DENIED' in o and 'example.com' in o


def main():
    failed = 0
    for name, command, ok in checks():
        code, out = run(command)
        good = ok(code, out)
        failed += not good
        print(('PASS ' if good else 'FAIL ') + name + ('' if good else f'  (exit {code}: {out.strip()[-300:]})'), flush=True)
    print(f'{failed} failed')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
