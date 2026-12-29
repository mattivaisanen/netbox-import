"""
Words that files use for NetBox's fields and values, in English and Finnish.

NetBox's own translations cover the other languages (see columns.py). Add
words in lower case. A word may stand for several fields: the values of the
column then decide which one it is.
"""
import re
import unicodedata

#: Field -> column names. The field's own name and label are always known.
FIELDS = {
    'name': ('hostname', 'host name', 'host', 'device name', 'device', 'computer name', 'vm name', 'vm', 'node',
             'system name', 'nimi', 'laitteen nimi', 'laitenimi', 'laite', 'palvelin', 'verkkonimi'),
    'site': ('site name', 'location', 'office', 'branch', 'building', 'campus',
             'toimipiste', 'toimipaikka', 'kohde', 'sijainti', 'rakennus'),
    'location': ('floor', 'room', 'area', 'location', 'sijainti', 'kerros', 'huone', 'tila'),
    'rack': ('cabinet', 'rack name', 'räkki', 'laitekaappi', 'kaappi'),
    'position': ('u', 'unit', 'rack unit', 'rack position', 'u position', 'ru', 'position u', 'paikka', 'räkkipaikka'),
    'face': ('rack face', 'side', 'puoli'),
    'manufacturer': ('vendor', 'brand', 'make', 'oem', 'valmistaja', 'merkki'),
    'device_type': ('model', 'device model', 'hardware', 'hardware model', 'product', 'type',
                    'malli', 'laitemalli', 'tyyppi', 'laitetyyppi'),
    'role': ('device role', 'function', 'purpose', 'category', 'type', 'rooli', 'käyttötarkoitus', 'tyyppi'),
    'status': ('state', 'lifecycle', 'tila', 'status'),
    'serial': ('serial', 'serial no', 'serial nr', 's/n', 'sn', 'serialnumber', 'service tag', 'sarjanumero',
               'sarjanro'),
    'asset_tag': ('asset', 'asset id', 'asset number', 'asset no', 'inventory number', 'inventory id', 'inventory tag',
                  'laitetunnus', 'inventaarionumero', 'inventaario'),
    'platform': ('os', 'operating system', 'software', 'käyttöjärjestelmä', 'alusta'),
    'tenant': ('customer', 'owner', 'department', 'asiakas', 'omistaja', 'osasto', 'vuokralainen'),
    'description': ('info', 'kuvaus', 'selite'),
    'comments': ('comment', 'notes', 'note', 'remarks', 'remark', 'additional info', 'additional information',
                 'huomautukset', 'huomautus', 'huom', 'lisätiedot', 'lisätieto', 'kommentit', 'kommentti'),
    'tags': ('tag', 'labels', 'tunnisteet'),
    'mgmt_ip': ('ip', 'ip address', 'ipv4', 'ipv4 address', 'management ip', 'mgmt ip', 'primary ip', 'address',
                'ip-osoite', 'ip osoite', 'hallintaosoite', 'hallinta-ip', 'osoite'),
    'mgmt_mac': ('mac', 'mac address', 'ethernet address', 'physical address', 'mac-osoite', 'mac osoite'),
    'mgmt_dns': ('dns', 'dns record', 'dns entry', 'dns hostname', 'fqdn', 'fully qualified domain name', 'dns-nimi'),
    'mgmt_interface': ('management interface', 'mgmt interface', 'hallintaliitäntä'),
    'mac_address': ('mac', 'mac address', 'physical address', 'mac-osoite', 'mac osoite'),
    'address': ('ip', 'ip address', 'ipv4', 'ipv4 address', 'ip-osoite', 'ip osoite', 'osoite'),
    'dns_name': ('dns', 'fqdn', 'hostname', 'dns-nimi'),
    'prefix': ('network', 'subnet', 'cidr', 'verkko', 'aliverkko'),
    'vid': ('vlan', 'vlan id', 'vlan-id', 'vlanid', 'vlan number', 'vlan-numero', 'vlan tunnus'),
    'interface': ('port', 'interface name', 'portti', 'liitäntä'),
    'device': ('hostname', 'device name', 'host', 'laite', 'laitteen nimi'),
    'virtual_machine': ('vm', 'vm name', 'virtual server', 'virtuaalikone', 'virtuaalipalvelin'),
    'cluster': ('klusteri', 'cluster name'),
    'vcpus': ('cpu', 'cpus', 'cores', 'vcpu', 'num cpus', 'prosessorit', 'suorittimet'),
    'memory': ('ram', 'memory mb', 'memory (mb)', 'muisti'),
    'disk': ('disk mb', 'storage', 'levy', 'levytila'),
    'type': ('media type', 'interface type', 'port type', 'tyyppi'),
    'mtu': ('mtu size',),
    'enabled': ('active', 'up', 'käytössä'),
    'u_height': ('height', 'rack height', 'units', 'korkeus'),
    'vrf': ('routing table',),
    'end_of_sale': ('end of sales', 'end of sale date', 'eos', 'eos date', 'last order date', 'last day to order',
                    'myynnin päättyminen', 'myynti päättyy'),
    'end_of_maintenance': ('end of maintenance date', 'end of software maintenance', 'end of sw maintenance',
                           'ylläpidon päättyminen', 'ylläpito päättyy'),
    'end_of_security': ('end of security support', 'end of security updates', 'end of security fixes',
                        'end of vulnerability support', 'last security update', 'tietoturvatuen päättyminen',
                        'tietoturvapäivitykset päättyvät'),
    'last_contract_attach': ('last contract attach date', 'end of new service attachment'),
    'last_contract_renewal': ('last contract renewal date', 'end of service contract renewal'),
    'end_of_support': ('end of support date', 'last date of support', 'last day of support', 'ldos', 'end of service',
                       'end of service life', 'eosl', 'eos', 'eos date', 'eol', 'eol date', 'end of life',
                       'end of life date', 'tuen päättyminen', 'tuki päättyy', 'elinkaaren loppu'),
    'latitude': ('lat', 'leveysaste'),
    'longitude': ('lon', 'lng', 'long', 'pituusaste'),
}

#: Column names that not everybody uses for the same thing. The user is asked to review their match.
UNCLEAR = {'eos', 'eos date', 'eol', 'eol date', 'end of life', 'end of life date', 'end of service',
           'elinkaaren loppu'}

#: Choice value -> words used for it. Suggested, never applied without a click.
CHOICES = {
    'active': ('in use', 'in service', 'in production', 'production', 'live', 'online', 'running', 'up', 'ok',
               'enabled', 'deployed', 'operational', 'powered on', 'poweredon', 'käytössä', 'tuotannossa', 'aktiivinen',
               'päällä'),
    'planned': ('ordered', 'reserved', 'future', 'on order', 'suunniteltu', 'tilattu', 'tulossa'),
    'staged': ('ready', 'configured', 'prepared', 'valmisteltu', 'esiasennettu'),
    'inventory': ('spare', 'stock', 'in stock', 'storage', 'in storage', 'warehouse', 'varastossa', 'varalla',
                  'varasto'),
    'offline': ('down', 'off', 'powered off', 'poweredoff', 'stopped', 'pois päältä', 'sammutettu'),
    'failed': ('broken', 'faulty', 'defective', 'error', 'rikki', 'viallinen', 'epäkunnossa'),
    'decommissioning': ('decommissioned', 'retired', 'removed', 'end of life', 'eol', 'to be removed', 'scrapped',
                        'poistumassa', 'poistettu', 'poistettu käytöstä', 'romutettu'),
    'retired': ('closed', 'suljettu', 'poistettu'),
    'reserved': ('varattu',),
    'deprecated': ('old', 'obsolete', 'vanhentunut'),
    'dhcp': ('dynamic', 'dynaaminen'),
    'container': ('parent', 'summary', 'aggregate', 'supernet'),
    'front': ('f', 'etu', 'edessä', 'etupuoli'),
    'rear': ('back', 'r', 'b', 'taka', 'takana', 'takapuoli'),
}

YES = {'yes', 'y', 'true', '1', 'x', 'on', 'enabled', 'kyllä', 'k', 'tosi', 'ja', 'oui', 'si', 'sí'}
NO = {'no', 'n', 'false', '0', 'off', 'disabled', 'ei', 'e', 'epätosi', 'nein', 'non'}

#: Cells that say "nothing here".
BLANKS = {'-', '–', '—', '--', 'n/a', '#n/a', 'null', '#ref!', '#value!', '#name?', '#div/0!', '#null!', '#num!'}

#: First cell of a row with totals below a list.
TOTALS = {'total', 'totals', 'grand total', 'sum', 'yhteensä', 'summa', 'gesamt', 'summe', 'totalt'}

_SECRET = re.compile(
    r'pass\s*word|passwd|\bpwd\b|passphrase|secret|\bpsk\b|shared key|api key|private key|snmp community|\bcommunity\b'
    r'|credential|salasana|tunnuslause|passwort|kennwort|mot de passe|contraseña|lösenord',
    re.IGNORECASE,
)


def is_secret(header):
    """True for a column name that announces passwords or keys. Such a column is never stored."""
    return bool(_SECRET.search(str(header).replace('_', ' ')))


def simplify(text):
    """
    Text for comparing: lower case, without accents, spaces and punctuation.
    "Birch-Hall 2" and "birchhall2" become the same, and so do "räkki" and "rakki".
    """
    text = unicodedata.normalize('NFKD', str(text).casefold())
    return ''.join(c for c in text if c.isalnum())


def model_key(text):
    """A model or part number for comparing. A plus sign makes it another model."""
    return simplify(str(text).replace('+', 'plus'))
