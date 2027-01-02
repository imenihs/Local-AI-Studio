"""SSHホスト名の名前解決検証（DNSリバインディング検出）。

役割: ホスト名で指定された接続先を、接続前に名前解決して検証する。
設定時点の判定（config.is_lan_host）は名前の形しか見ないため、
``my-pc`` のようなLAN内名が解決先ではLAN外IPへ向く
（DNSリバインディング相当）ケースをここで塞ぐ。

- IP直接指定は対象外（従来通り。解決自体を行わない）。
- 解決結果に許可範囲（LAN/VPN: config._LAN_NETWORKS）外のアドレスが
  1つでも混ざれば拒否する。sshがどれを選ぶか分からないため、
  「全部が範囲内」でなければ接続させない（fail-closed）。
  ``allow_public_host`` を明示した接続先だけ範囲チェックを外す。
- 初回に検証を通った解決結果（アドレス集合）を固定（pin）し、
  以後の接続で集合が変わったら拒否する。DHCP等で正当に変わった
  場合は、設定再読込・再起動で固定を捨ててから接続し直す運用。
  固定はプロセス内のみで、再起動後の初回解決は範囲内である限り
  信頼する（ホスト鍵の厳密照合が別途、相手の同一性を担保する）。
- 検証したアドレスへ実際に接続させるため、executor は解決済みIPを
  ssh の ``Hostname`` オプションで固定し、``HostKeyAlias`` に元の
  ホスト名を渡す。検証と接続の間に再解決が挟まらない（TOCTOU対策）
  のと、known_hosts 照合が従来のホスト名キーで行われることを両立
  させるためである。

resolver は差し替え可能（テストで実DNSを使わないため）。
"""
import ipaddress
import socket

from .config import _LAN_NETWORKS


def is_ip_literal(host):
    """IP直接指定（v4/v6、ゾーン付き含む）なら True。"""
    if not isinstance(host, str):
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _default_resolver(host):
    # SOCK_STREAM指定で重複を減らす。ポートは解決結果に影響しない。
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    addresses = []
    for _family, _type, _proto, _canon, sockaddr in infos:
        address = sockaddr[0]
        # link-local IPv6 はゾーン（scope id）が無いと接続できないため
        # 保持する。範囲判定ではゾーンを外して評価する。
        if len(sockaddr) > 3 and sockaddr[3] and '%' not in address:
            address = '%s%%%d' % (address, sockaddr[3])
        addresses.append(address)
    return addresses


def resolve_addresses(host, resolver=None):
    """ホスト名を解決し、重複を除いたアドレス列（解決順）を返す。

    解決失敗は OSError（socket.gaierror 含む）をそのまま伝播する。
    呼び出し側が「接続前に拒否」として扱う。
    """
    raw = (resolver or _default_resolver)(host)
    addresses = []
    for address in raw or []:
        if isinstance(address, str) and address and address not in addresses:
            addresses.append(address)
    return tuple(addresses)


def _in_allowed_range(address):
    try:
        ip = ipaddress.ip_address(address.split('%', 1)[0])
    except ValueError:
        return False
    return any(ip in net for net in _LAN_NETWORKS)


def check_resolved_addresses(host, addresses, allow_public_host=False,
                             pinned=None):
    """解決結果を検証し、拒否理由（文字列）か None を返す。

    pinned は初回検証を通ったアドレス集合（frozenset）。集合が
    変わっていれば、範囲内であっても変化として拒否する。
    """
    if not addresses:
        return ('SSH host %r did not resolve to any address; '
                'refusing to connect' % host)
    if not allow_public_host:
        outside = [a for a in addresses if not _in_allowed_range(a)]
        if outside:
            return ('SSH host %r resolves outside the LAN/VPN range '
                    '(%s); refusing to connect (possible DNS '
                    'rebinding). Use an IP literal or allow '
                    'addresses outside the LAN for this target in the '
                    'SSH section of /remote' % (host, ', '.join(outside)))
    if pinned is not None and frozenset(addresses) != pinned:
        return ('SSH host %r resolution changed (%s -> %s); refusing '
                'to connect (possible DNS rebinding). Reload the '
                'remote settings or restart to accept the new '
                'address' % (host, ', '.join(sorted(pinned)),
                             ', '.join(sorted(addresses))))
    return None
