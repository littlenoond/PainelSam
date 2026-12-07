# -*- coding: utf-8 -*-
"""
Painel Sam — otimização do Windows 10 para jogos, com as configurações de um perfil.

1. Na primeira vez que abre num PC, o painel faz a "leitura original": anota como cada configuração está
   (Documentos\\PainelSam\\leitura-original.json). Nada é mudado.
2. O perfil em uso é a referência (o SamPowerPlan vem junto; cada pessoa pode criar ou importar o seu).
   Cada opção tem uma chave:
   ligada = igual ao perfil; desligada = volta ao valor da leitura original.
   "Transformar este Windows" liga todas; "Voltar ao original" desliga todas.
3. "Salvar perfil" escolhe quais opções entram e grava um arquivo em Documentos\\PainelSam\\Perfis, sem mudar o PC.
4. Debloat: o usuário escolhe quais apps que vêm com o Windows remover.
O painel anota "valor antigo -> novo" em Documentos\\PainelSam\\Logs\\painel-sam.log.

Rodar:    python PainelSam.py              (pede administrador sozinho)
Capturar: python PainelSam.py --capture [arquivo.json]   (grava o perfil deste PC sem abrir a janela)
Teste:    python PainelSam.py --selftest   (captura e compara com este mesmo PC, não altera nada)
"""
import base64
import ctypes
import datetime
import fnmatch
import html
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import _tkinter
import tkinter as tk
import winreg
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter import font as tkfont

# Versão do painel: só aqui. O compilar.bat lê daqui para a ficha do .exe (Propriedades > Detalhes).
VERSAO = '1.0.0'
AUTOR = 'ADHDMind.exe'

# ============================================================== caminhos

if getattr(sys, 'frozen', False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))


def documents_dir():
    """Pasta Documentos de verdade (também quando foi movida para outro disco ou para o OneDrive)."""
    buf = ctypes.create_unicode_buffer(260)
    try:
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:  # 5 = CSIDL_PERSONAL
            return buf.value
    except OSError:
        pass
    return os.path.join(os.path.expanduser('~'), 'Documents')


# Tudo o que o painel grava fica numa pasta só, Documentos\PainelSam (não importa onde está o .exe):
# a leitura original, o estado, o histórico e, em Documentos\PainelSam\Perfis, os perfis.
DATA_DIR = os.path.join(documents_dir(), 'PainelSam')
LOG_DIR = os.path.join(DATA_DIR, 'Logs')
LOG_FILE = os.path.join(LOG_DIR, 'painel-sam.log')
STATE_FILE = os.path.join(DATA_DIR, 'painel-estado.json')
# Leitura original: como cada configuração estava neste PC na primeira vez que o painel abriu. Desligar uma
# opção volta para o valor daqui. Nunca é refeita sozinha (senão perderia o "antes").
SNAPSHOT_FILE = os.path.join(DATA_DIR, 'leitura-original.json')

WINDIR = os.environ.get('WINDIR', r'C:\Windows')
SYSDRIVE = os.environ.get('SystemDrive', 'C:') + '\\'
LOCAL = os.environ.get('LOCALAPPDATA', '')
COMPUTER = os.environ.get('COMPUTERNAME', 'PC')
# Python 32 bits em Windows 64 bits enxerga System32 redirecionado; Sysnative resolve.
_WOW = struct.calcsize('P') == 4 and 'PROCESSOR_ARCHITEW6432' in os.environ
SYS32 = os.path.join(WINDIR, 'Sysnative' if _WOW else 'System32')
POWERCFG = os.path.join(SYS32, 'powercfg.exe')
BCDEDIT = os.path.join(SYS32, 'bcdedit.exe')
SCHTASKS = os.path.join(SYS32, 'schtasks.exe')
SCEXE = os.path.join(SYS32, 'sc.exe')
TZUTIL = os.path.join(SYS32, 'tzutil.exe')
POWERSHELL = os.path.join(SYS32, 'WindowsPowerShell', 'v1.0', 'powershell.exe')
NO_WINDOW = subprocess.CREATE_NO_WINDOW

GUID_RX = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')

# ============================================================== log e arquivos

_log_lock = threading.Lock()


def log(msg):
    """Anota no histórico. Se não der para gravar (ex.: "Acesso controlado a pastas" do Defender), segue sem anotar:
    o histórico nunca pode interromper uma aplicação no meio."""
    line = f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n'
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with _log_lock, open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(line)
    except OSError:
        pass


def save_json(path, data):
    """Grava num arquivo temporário e só então troca: se o PC desligar no meio, o arquivo não fica corrompido."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_json(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


_state_lock = threading.Lock()


def load_state(strict=False):
    # Se o arquivo principal estiver corrompido, usa a cópia reserva.
    paths = (STATE_FILE, STATE_FILE + '.bak')
    for path in paths:
        try:
            s = load_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(s, dict):
            return s
    if strict and any(os.path.exists(p) for p in paths):
        # Para gravar: começar do zero apagaria o que o painel lembra (perfil em uso, o que já aplicou).
        raise OSError(f'não foi possível ler {STATE_FILE}')
    return {}


def update_state(fn):
    """Lê o estado, deixa fn mudar e grava, guardando a versão anterior em .bak."""
    with _state_lock:
        s = load_state(strict=True)
        fn(s)
        if os.path.exists(STATE_FILE):
            shutil.copy2(STATE_FILE, STATE_FILE + '.bak')
        save_json(STATE_FILE, s)


def save_state(**kw):
    try:
        update_state(lambda s: s.update(kw))
    except OSError:
        pass


# O que o painel já aplicou neste PC, por item ({id: dados no formato do perfil}). Desligar e "Voltar ao
# original" desfazem isso mesmo depois de trocar de perfil (o perfil novo pode não ter o que o antigo mudou).
def merge_data(old, new):
    if old is None:
        return new
    if new is None or type(old) is not type(new):   # formato de outra versão: fica o mais novo
        return old if new is None else new
    if isinstance(new, dict):
        # Um nível a mais (ex.: 'placas' das placas de rede e do DNS): o que só o perfil antigo mudou continua
        # lembrado, para o desligar voltar também.
        return {**old, **{k: {**old[k], **v} if isinstance(v, dict) and isinstance(old.get(k), dict) else v
                          for k, v in new.items()}}
    try:   # Reg e dispositivos: lista [chave, nome, tipo, valor]
        seen = {(e[0].lower(), e[1].lower()) for e in new}
        return [e for e in old if (e[0].lower(), e[1].lower()) not in seen] + new
    except (TypeError, IndexError, AttributeError):
        return new


def applied_data():
    return load_state().get('applied', {})


def remember_applied(item_id, data):
    def fn(s):
        a = s.setdefault('applied', {})
        a[item_id] = merge_data(a.get(item_id), data)
    update_state(fn)


def forget_applied(item_id):
    update_state(lambda s: s.setdefault('applied', {}).pop(item_id, None))


def machine_id():
    """Identidade deste Windows (muda ao reinstalar; o nome do PC pode ser trocado, este não)."""
    hive, sub = winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography'
    try:
        with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            return str(winreg.QueryValueEx(k, 'MachineGuid')[0])
    except OSError:
        return ''


def load_snapshot():
    """Leitura original deste PC ({'criado', 'items': {id: dados}}) ou None se ainda não foi feita.
    Uma leitura de outro PC (Documentos sincronizado pelo OneDrive, backup restaurado) não serve aqui: desligar
    gravaria os valores do outro PC. Ela é guardada com outro nome e este PC ganha a leitura dele."""
    for path in (SNAPSHOT_FILE, SNAPSHOT_FILE + '.bak'):
        try:
            s = load_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(s, dict) and isinstance(s.get('items'), dict):
            if s.get('maquina') and machine_id() and s['maquina'] != machine_id():
                other = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', str(s.get('computador', '?')))[:40]
                stamp = f'{datetime.datetime.now():%Y-%m-%d %H%M%S}'
                try:
                    for p in (SNAPSHOT_FILE, SNAPSHOT_FILE + '.bak'):
                        if os.path.exists(p):
                            os.replace(p, os.path.join(DATA_DIR, f'leitura-original de outro PC ({other}) {stamp}'
                                                                 f'{".bak" if p.endswith(".bak") else ""}.json'))
                except OSError as e:
                    # Não deu para tirar do caminho: o painel abre, mas sem leitura (as chaves ficam bloqueadas e a
                    # leitura nova avisa o erro de gravação).
                    log(f'Leitura original de outro PC ({other}) não pôde ser guardada à parte: {e}')
                    return None
                log(f'Leitura original de outro PC ({other}) guardada à parte; este PC terá a dele.')
                return None
            return s
    return None


# ============================================================== processos

def run(args, timeout=180):
    """Executa um programa sem janela. Retorna (código, stdout, stderr); travou mais de timeout segundos = erro."""
    try:
        p = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, '', f'o Windows não respondeu em {timeout // 60} minutos'
    dec = lambda b: (b or b'').decode('oem', errors='replace')
    return p.returncode & 0xFFFFFFFF, dec(p.stdout), dec(p.stderr)


def run_ok(args):
    code, out, err = run(args)
    if code != 0:
        raise RuntimeError(f'{os.path.basename(args[0])} falhou: {(err or out).strip()}')
    return out


def psq(s):
    """Texto entre aspas simples para PowerShell."""
    # O PowerShell também fecha aspas com ‘ ’ ‚ ‛: todas são dobradas.
    return "'" + re.sub("(['‘’‚‛])", r'\1\1', str(s)) + "'"


def _clean_ps_error(err):
    if err.startswith('#< CLIXML'):
        err = ''.join(re.findall(r'<S S="Error">(.*?)</S>', err, re.S))
        err = html.unescape(err.replace('_x000D__x000A_', '\n'))
    lines = [l.strip() for l in err.splitlines() if l.strip()]
    skip = ('At line', 'No linha', 'Em linha', 'CategoryInfo', 'FullyQualifiedErrorId', '+')
    keep = [l for l in lines if not l.startswith(skip)]
    return (keep or lines or ['erro desconhecido'])[0]


# O script vai às claras pela entrada padrão (em UTF-8), não codificado em base64 na linha de comando e sem
# pular a política de execução: é o jeito de um programa normal, não o de um vírus escondendo o que roda.
_PS_RUNNER = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
              "$entrada = New-Object IO.StreamReader([Console]::OpenStandardInput(), [Text.Encoding]::UTF8); "
              "try { & ([scriptblock]::Create($entrada.ReadToEnd())) } "
              "catch { $e = $_.Exception; if ($e.InnerException) { $e = $e.InnerException }; "
              "[Console]::Error.WriteLine($e.Message); exit 1 }")


def ps(script, timeout=600):
    """Roda um trecho de PowerShell e devolve a saída. Erro (ou mais de timeout segundos) vira RuntimeError."""
    full = "$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'\n" + script
    try:
        p = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-Command', _PS_RUNNER],
                           input=full.encode('utf-8'), capture_output=True, creationflags=NO_WINDOW, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'o Windows não respondeu em {timeout // 60} minutos') from None
    out = p.stdout.decode('utf-8', errors='replace').strip()
    if p.returncode != 0:
        try:  # erro de sintaxe sai antes de trocar a saída para UTF-8: aí vem no código de página do console
            err = p.stderr.decode('utf-8')
        except UnicodeDecodeError:
            err = p.stderr.decode('oem', errors='replace')
        raise RuntimeError(_clean_ps_error(err))
    return out


def ps_json(script):
    """Roda PowerShell e devolve sempre uma lista (resultado convertido de JSON)."""
    out = ps('$r = @(' + script + '); if ($r.Count) { ConvertTo-Json -InputObject $r -Depth 4 -Compress }')
    return json.loads(out) if out else []


# ============================================================== registro

HIVES = {'HKCU': winreg.HKEY_CURRENT_USER, 'HKLM': winreg.HKEY_LOCAL_MACHINE}
WOW64 = winreg.KEY_WOW64_64KEY


def _split(path):
    hive, sub = path.split('\\', 1)
    return HIVES[hive], sub


def reg_read(path, name):
    """(valor, tipo) ou (None, None) se não existir."""
    hive, sub = _split(path)
    try:
        with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | WOW64) as k:
            v, t = winreg.QueryValueEx(k, name)
    except OSError:
        return None, None
    return (b'' if v is None else v), t


def reg_values(path):
    """[(nome, valor, tipo)] de uma chave."""
    hive, sub = _split(path)
    out = []
    try:
        with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | WOW64) as k:
            i = 0
            while True:
                try:
                    n, v, t = winreg.EnumValue(k, i)
                except OSError:
                    break
                out.append((n, b'' if v is None else v, t))
                i += 1
    except OSError:
        pass
    return out


def reg_subkeys(path):
    hive, sub = _split(path)
    keys = []
    try:
        with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | WOW64) as k:
            i = 0
            while True:
                try:
                    keys.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
    except OSError:
        pass
    return keys


def reg_exists(path):
    hive, sub = _split(path)
    try:
        winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | WOW64).Close()
    except OSError:
        return False
    return True


def reg_walk(path, depth=None):
    """(chave, valores) da chave e das subchaves. depth 0 = só ela; None = todas."""
    yield path, reg_values(path)
    if depth == 0:
        return
    for s in reg_subkeys(path):
        yield from reg_walk(path + '\\' + s, None if depth is None else depth - 1)


def reg_write(path, name, rtype, value):
    """Grava um valor; value=None apaga."""
    hive, sub = _split(path)
    if value is None:
        try:
            with winreg.OpenKey(hive, sub, 0, winreg.KEY_SET_VALUE | WOW64) as k:
                winreg.DeleteValue(k, name)
        except FileNotFoundError:
            pass
        return
    with winreg.CreateKeyEx(hive, sub, 0, winreg.KEY_SET_VALUE | WOW64) as k:
        winreg.SetValueEx(k, name, 0, rtype, value)


# No perfil (JSON) binários viram texto hexadecimal; o resto vai como está.
def enc(value):
    if isinstance(value, (bytes, bytearray)):
        return value.hex().upper()
    return value


def dec(value, rtype):
    if value is None:
        return None
    if rtype in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
        return str(value)
    if rtype in (winreg.REG_DWORD, winreg.REG_QWORD):
        return int(value)
    if rtype == winreg.REG_MULTI_SZ:
        return list(value)
    return bytes.fromhex(value) if isinstance(value, str) else bytes(value)


def show(value):
    if value is None:
        return '(não existe)'
    if isinstance(value, (bytes, bytearray)):
        h = value.hex(' ').upper()
        return h if len(h) <= 70 else h[:67] + '…'
    if isinstance(value, list):
        return ' | '.join(value) or '(vazio)'
    if isinstance(value, str):
        return f'"{value}"'
    return str(value)


def indirect(text):
    """Converte nomes "@arquivo.dll,-123" no texto de verdade."""
    if not text or not text.startswith('@'):
        return text
    buf = ctypes.create_unicode_buffer(512)
    try:
        if ctypes.windll.shlwapi.SHLoadIndirectString(text, buf, 512, None) == 0:
            return buf.value
    except OSError:
        pass
    return text


# ============================================================== tipos de item
#
# Cada tipo sabe: capturar (ler deste PC), comparar (diferenças entre uns dados e este PC) e aplicar (só as
# diferenças escolhidas). Os mesmos dados servem para o perfil (ligar) e para a leitura original (desligar).

# kept = motivo quando o painel NÃO aplica essa diferença neste PC (quebraria algo nele); aparece em "Ver valores".
Change = namedtuple('Change', 'key label old new kept', defaults=(None,))


def real(changes):
    """Só as diferenças que o painel aplica (sem as mantidas neste PC para não quebrar algo)."""
    return [c for c in changes if not c.kept]


class Kind:
    def capture(self):
        raise NotImplementedError

    def changes(self, data):
        raise NotImplementedError

    def apply(self, data, keys, say):
        """Aplica as diferenças com chave em keys. Devolve (valores de antes, [erros])."""
        raise NotImplementedError

    def revert_data(self, prof, snap):
        """Dados para desligar: a leitura original (snap), só no que o perfil (prof) mexe."""
        if isinstance(prof, dict) and isinstance(snap, dict):
            return {k: snap[k] for k in prof if k in snap}
        return snap


class Original(list):
    """Dados da leitura original (desligar): são os valores deste PC e nunca passam pelo ajuste ao processador."""


SKIP = object()   # resposta de um ajuste ao processador: este valor não serve neste PC, não grava


def cpu_threads():
    return os.cpu_count() or 1


def adapt_affinity(name, want):
    """Afinidade do MMCSS (máscara de processadores) ajustada a este PC. "Todos menos o núcleo 0" (ex.: 4094 num
    processador de 12 threads) vira "todos menos o núcleo 0" deste PC; outra máscara perde os núcleos que este PC
    não tem. Se não sobrar nenhum núcleo, o valor não é gravado."""
    if name.lower() != 'affinity' or not isinstance(want, int) or want <= 0:
        return want
    full = (1 << min(cpu_threads(), 32)) - 1
    new = full & ~1 if want >= 2 and (want + 2) & (want + 1) == 0 else want & full
    return new or SKIP


def adapt_kernel(name, want):
    """Threads de trabalho extras do sistema: uma por thread do processador deste PC (o Windows aceita até 16)."""
    if name.lower() in ('additionalcriticalworkerthreads', 'additionaldelayedworkerthreads') \
            and isinstance(want, int) and want > 0:
        return min(cpu_threads(), 16)
    return want


class Reg(Kind):
    """Valores de registro. Cada fonte é:
    ('v', chave, [nomes])        valores fixos — se não existem no perfil, são apagados ao aplicar;
    ('k', chave, depth, nomes)   todos os valores da chave (depth 0 = só ela, None = todas as subchaves;
                                 nomes=None = qualquer nome)."""

    def __init__(self, *sources, exclude=(), guard=None, adapt=None):
        self.sources = sources
        self.exclude = [e.lower() for e in exclude]
        self.guard = guard   # guard(nome, valor atual, valor do perfil) -> True pula (quebraria algo neste PC)
        self.adapt = adapt   # adapt(nome, valor do perfil) -> valor para este processador (ou SKIP)

    def _want(self, data, name, v, t):
        want = dec(v, t)
        if self.adapt and want is not None and not isinstance(data, Original):
            want = self.adapt(name, want)
        return want

    def _skipped(self, key, name):
        full = f'{key}\\{name}'.lower()
        return any(full == e or full.startswith(e + '\\') for e in self.exclude)

    def covers(self, key, name):
        """O valor faz parte deste item (pela definição atual das fontes)? Perfis de outras versões podem trazer
        valores a mais: esses são ignorados, para nunca gravar nem apagar algo que a leitura original não cobre."""
        k, n = key.lower(), name.lower()
        for src in self.sources:
            if src[0] == 'v':
                if k == src[1].lower() and n in (x.lower() for x in src[2]):
                    return True
            else:
                _, root, depth, names = src
                root = root.lower()
                if k != root and not k.startswith(root + '\\'):
                    continue
                extra = 0 if k == root else k[len(root) + 1:].count('\\') + 1
                if (depth is None or extra <= depth) and (names is None or n in (x.lower() for x in names)) \
                        and not self._skipped(key, name):
                    return True
        return False

    def _mine(self, data):
        return [e for e in data if self.covers(e[0], e[1])]

    def capture(self):
        entries = []
        for src in self.sources:
            if src[0] == 'v':
                _, path, names = src
                for n in names:
                    v, t = reg_read(path, n)
                    entries.append([path, n, t, enc(v)])
            else:
                _, path, depth, names = src
                for key, vals in reg_walk(path, depth):
                    for n, v, t in vals:
                        if n and (names is None or n in names) and not self._skipped(key, n):
                            entries.append([key, n, t, enc(v)])
        return entries

    def changes(self, data):
        out = []
        for path, name, t, v in self._mine(data):
            want = self._want(data, name, v, t)
            if want is SKIP:
                continue
            cur, ct = reg_read(path, name)
            if want is None and cur is None or cur is not None and ct == t and cur == want:
                continue
            kept = self.guard(name, cur, want) if self.guard else None
            out.append(Change(f'{path}\\{name}', f'{path}\\{name}', show(cur), show(want), kept or None))
        return out

    def apply(self, data, keys, say):
        backup, errors = [], []
        for path, name, t, v in self._mine(data):
            if f'{path}\\{name}' not in keys:
                continue
            cur, ct = reg_read(path, name)
            try:
                want = self._want(data, name, v, t)
                if want is SKIP:
                    continue
                reg_write(path, name, t, want)
            except OSError as e:
                errors.append(f'{path}\\{name}: {e.strerror or e}')
                continue
            except (ValueError, TypeError, OverflowError):   # valor que não cabe no tipo (perfil editado à mão)
                errors.append(f'{path}\\{name}: valor inválido no perfil')
                continue
            backup.append([path, name, ct, enc(cur)])
            log(f'  REG  {path}\\{name}: {show(cur)} -> {show(want)}')
        return backup, errors

    def revert_data(self, prof, snap):
        """Fonte 'v': a leitura tem a entrada de cada nome (com valor ou "não existia"); se não tem (nome
        acrescentado depois), não se sabe o original e o valor fica como está.
        Fonte 'k': a leitura guardou tudo o que existia dentro da chave; o que não está lá não existia: apaga."""
        before = {(p.lower(), n.lower()): (t, v) for p, n, t, v in snap}
        out = Original()
        for p, n, _, _ in self._mine(prof):
            key = (p.lower(), n.lower())
            if key in before:
                out.append([p, n, *before[key]])
            elif not any(s[0] == 'v' and p.lower() == s[1].lower() for s in self.sources):
                out.append([p, n, None, None])
        return out


# ------------------------------------------------------------- hardware deste PC
#
# Um perfil feito num desktop pode quebrar coisas em outro tipo de PC (Wi-Fi de notebook, sensores, hibernação,
# Frame Generation da NVIDIA, virtualização). Nesses casos o painel pula só aquele ajuste naquele PC.

_hw, _hw_lock = None, threading.Lock()


def hardware():
    """{'wifi', 'sensor', 'battery', 'nvidia'}: o que este PC tem. Lido uma vez. Se não der para ler, tudo True
    (na dúvida, protege)."""
    global _hw
    with _hw_lock:
        if _hw is None:
            try:
                rows = ps_json(
                    "$a = @(Get-NetAdapter -Physical -ErrorAction SilentlyContinue); "
                    "$p = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue); "
                    # Notebook pelo tipo de gabinete; bateria só conta se o gabinete não for de desktop (um nobreak
                    # USB aparece como bateria).
                    "$c = @((Get-CimInstance Win32_SystemEnclosure -ErrorAction SilentlyContinue).ChassisTypes); "
                    "$b = @(Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue).Count; "
                    "[pscustomobject]@{wifi=[bool]@($a | ? { $_.NdisPhysicalMedium -eq 9 }).Count; "
                    "sensor=[bool]@($p | ? { $_.Class -eq 'Sensor' }).Count; "
                    "battery=([bool]@($c | ? { $_ -in 8,9,10,11,12,14,18,21,30,31,32 }).Count -or "
                    "($b -and -not @($c | ? { $_ -in 3,4,5,6,7,13,15,16,35,36 }).Count)); "
                    "nvidia=[bool]@(Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | "
                    "? { $_.AdapterCompatibility -match 'NVIDIA' }).Count}")
                _hw = {k: bool(v) for k, v in rows[0].items()}
            except (RuntimeError, ValueError, IndexError, AttributeError):
                _hw = {'wifi': True, 'sensor': True, 'battery': True, 'nvidia': True}
            log(f'Hardware deste PC: {_hw}')
        return _hw


_protected_logged = set()


def protected(what, reason):
    """Anota no histórico (uma vez) um ajuste pulado para não quebrar algo neste PC. Devolve o motivo (para o
    campo kept do Change)."""
    if what not in _protected_logged:
        _protected_logged.add(what)
        log(f'Protegido neste PC, não muda: {what} ({reason})')
    return reason


# ------------------------------------------------------------- serviços

SVC_ROOT = r'HKLM\SYSTEM\CurrentControlSet\Services'
# Serviços que o hardware precisa: neste PC, com esse hardware, nunca ficam "mais desligados" do que estão.
SVC_NEEDS = {'wlansvc': ('wifi', 'o Wi-Fi para de funcionar'),
             'sensorservice': ('sensor', 'rotação e brilho automático param'),
             'sensrsvc': ('sensor', 'rotação e brilho automático param'),
             'sensordataservice': ('sensor', 'rotação e brilho automático param'),
             'displayenhancementservice': ('battery', 'o brilho automático do notebook para')}
START_TEXT = {0: 'Boot', 1: 'Sistema', 2: 'Automático', 3: 'Manual', 4: 'Desativado'}
SC_START = {0: 'boot', 1: 'system', 2: 'auto', 3: 'demand', 4: 'disabled'}


def services_now():
    """{nome: [início, atraso]} dos serviços (não drivers) deste PC."""
    names = reg_subkeys(SVC_ROOT)
    lower = {n.lower() for n in names}
    out = {}
    for n in names:
        path = SVC_ROOT + '\\' + n
        typ, start = reg_read(path, 'Type')[0], reg_read(path, 'Start')[0]
        if not isinstance(typ, int) or typ < 0x10 or not isinstance(start, int):
            continue
        m = re.match(r'(.+)_[0-9a-fA-F]{4,8}$', n)
        if m and m.group(1).lower() in lower:
            continue  # cópia por usuário de um serviço modelo (ex.: CDPUserSvc_3c69b): o nome muda em cada PC
        delayed = reg_read(path, 'DelayedAutostart')[0]
        out[n] = [start, 1 if start == 2 and delayed else 0]
    return out


def start_text(s):
    return START_TEXT.get(s[0], str(s[0])) + (' (atraso)' if s[1] else '')


class Services(Kind):
    def capture(self):
        return services_now()

    @staticmethod
    def _needed(n, want, cur):
        need = SVC_NEEDS.get(n.lower())
        return need and want[0] > cur[0] and hardware()[need[0]] and protected(f'serviço {n}', need[1])

    def changes(self, data):
        cur = services_now()
        out = []
        for n, want in sorted(data.items(), key=lambda x: x[0].lower()):
            if n in cur and cur[n] != list(want):
                label = indirect(reg_read(SVC_ROOT + '\\' + n, 'DisplayName')[0] or n)
                out.append(Change(n, f'{label} ({n})' if label != n else n, start_text(cur[n]), start_text(want),
                                  self._needed(n, want, cur[n]) or None))
        return out

    def apply(self, data, keys, say):
        cur = services_now()
        backup, errors = {}, []
        for n in keys:
            if n not in cur:  # o serviço sumiu entre a comparação e a aplicação
                errors.append(f'{n}: o serviço não existe mais')
                continue
            err = set_service_start(n, data[n], cur[n])
            if err:
                errors.append(err)
            else:
                backup[n] = cur[n]
        return backup, errors


def set_service_start(name, want, cur):
    """Muda o tipo de início de um serviço ([início, atraso]). Devolve o erro, ou None se deu certo."""
    path = SVC_ROOT + '\\' + name
    try:
        reg_write(path, 'Start', winreg.REG_DWORD, want[0])
        if want[0] == 2 or want[1] or cur[1]:  # Automático: grava sempre (pode ter sobrado um "atraso" antigo)
            reg_write(path, 'DelayedAutostart', winreg.REG_DWORD, want[1])
    except OSError:
        # Alguns serviços protegem a chave; o sc.exe às vezes consegue.
        mode = 'delayed-auto' if want[1] else SC_START.get(want[0], 'demand')
        code, out, err = run([SCEXE, 'config', name, 'start=', mode])
        if code != 0:
            return f'{name}: {(err or out).strip() or "acesso negado"}'
    log(f'  SVC  {name}: {start_text(cur)} -> {start_text(want)}')
    return None


# Drivers do kernel que dá para desligar sem perigo (os outros drivers nunca são mexidos: um driver de boot
# desativado deixa o Windows sem iniciar).
SAFE_DRIVERS = ('bam', 'dam', 'Ndu', 'Beep', 'UCPD', 'GpuEnergyDrv')


def drivers_now():
    return {n: v for n in SAFE_DRIVERS for v in [reg_read(f'{SVC_ROOT}\\{n}', 'Start')[0]] if isinstance(v, int)}


class Drivers(Kind):
    """Tipo de início dos drivers de SAFE_DRIVERS. Driver que não existe num dos PCs é ignorado."""

    def capture(self):
        return drivers_now()

    def changes(self, data):
        cur = drivers_now()
        return [Change(n, f'Driver {n}', START_TEXT.get(cur[n], cur[n]), START_TEXT.get(want, want))
                for n, want in sorted(data.items()) if n in cur and isinstance(want, int) and cur[n] != want]

    def apply(self, data, keys, say):
        cur = drivers_now()
        backup, errors = {}, []
        for n in keys:
            try:
                if data[n] not in (1, 2, 3, 4):   # 1 = Sistema (o padrão do bam e do Beep); nunca 0 = Boot
                    raise ValueError
                reg_write(f'{SVC_ROOT}\\{n}', 'Start', winreg.REG_DWORD, data[n])
            except OSError as e:
                errors.append(f'{n}: {e.strerror or e}')
                continue
            except (ValueError, TypeError, OverflowError):
                errors.append(f'{n}: valor inválido no perfil')
                continue
            backup[n] = cur[n]
            log(f'  DRV  {n}: {START_TEXT.get(cur[n], cur[n])} -> {START_TEXT.get(data[n], data[n])}')
        return backup, errors


# ------------------------------------------------------------- tarefas agendadas

def tasks_now():
    rows = ps_json("Get-ScheduledTask | % { [pscustomobject]@{p=$_.TaskPath + $_.TaskName; s=[string]$_.State} }")
    return {r['p']: r['s'] != 'Disabled' for r in rows}


class Tasks(Kind):
    def capture(self):
        # Tarefas com o SID do usuário no nome não existem em outro PC.
        return {p: on for p, on in tasks_now().items() if not on and 'S-1-5-21' not in p}

    def changes(self, data):
        cur = tasks_now()
        txt = {True: 'ligada', False: 'desligada'}
        return [Change(p, p, txt[cur[p]], txt[on]) for p, on in sorted(data.items()) if p in cur and cur[p] != on]

    def apply(self, data, keys, say):
        cur = tasks_now()
        backup, errors = {}, []
        for p in keys:
            if p not in cur:  # a tarefa sumiu entre a comparação e a aplicação
                errors.append(f'{p}: a tarefa não existe mais')
                continue
            code, out, err = run([SCHTASKS, '/Change', '/TN', p, '/ENABLE' if data[p] else '/DISABLE'])
            if code != 0:
                errors.append(f'{p}: {(err or out).strip()}')
                continue
            backup[p] = cur[p]
            log(f'  TASK {p}: {"ligada" if cur[p] else "desligada"} -> {"ligada" if data[p] else "desligada"}')
        return backup, errors

    def revert_data(self, prof, snap):
        # A leitura só guarda as tarefas desligadas: as outras estavam ligadas.
        return {p: snap.get(p, True) for p in prof}


# ------------------------------------------------------------- energia

BUILTIN_PLANS = {'381b4222-f694-41f0-9685-ff5bb260df2e', '8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c',
                 'a1841308-3541-4fab-bc81-f71556f20b4a', 'e9a42b02-d5df-448d-aa00-03f14749eb61'}
BALANCED = '381b4222-f694-41f0-9685-ff5bb260df2e'
POWER_KEY = r'HKLM\SYSTEM\CurrentControlSet\Control\Power'


def power_plans():
    """[(guid, nome, ativo)]"""
    plans = []
    for line in run_ok([POWERCFG, '/list']).splitlines():
        m = GUID_RX.search(line)
        if m:
            n = re.search(r'\((.*)\)', line[m.end():])
            plans.append((m.group(0).lower(), n.group(1) if n else m.group(0), line.rstrip().endswith('*')))
    return plans


def plan_key(name):
    """Nome de plano para comparar: só letras ASCII, minúsculas. A saída do powercfg pode vir com acentos
    trocados (código de página), então "Desempenho Máximo" e "Desempenho MÃ¡ximo" viram a mesma coisa."""
    return ''.join(c for c in name if ord(c) < 128).lower().strip()


def delete_plan(guid):
    """Apaga um plano de energia deste PC (os planos que vêm com o Windows não). O Windows não apaga o plano ativo:
    antes o Equilibrado (ou outro plano) fica ativo. Devolve o nome do plano que ficou ativo, ou None."""
    plans = power_plans()
    if guid in BUILTIN_PLANS:
        raise RuntimeError('os planos que vêm com o Windows não são apagados pelo painel')
    plan = next((p for p in plans if p[0] == guid), None)
    if plan is None:
        raise RuntimeError('o plano não existe mais neste PC')
    switched = None
    if plan[2]:
        others = [p for p in plans if p[0] != guid]
        if not others:
            raise RuntimeError('é o único plano deste PC')
        other = next((p for p in others if p[0] == BALANCED), others[0])
        run_ok([POWERCFG, '/setactive', other[0]])
        switched = other[1]
    run_ok([POWERCFG, '/delete', guid])
    log(f'  POWER plano apagado: {plan[1]}' + (f' (ativo agora: {switched})' if switched else ''))
    return switched


def temp_pow():
    """Arquivo .pow temporário com nome único (as opções de energia rodam ao mesmo tempo)."""
    fd, path = tempfile.mkstemp(prefix='painelsam-', suffix='.pow')
    os.close(fd)
    return path


def hibernate_on():
    v = reg_read(POWER_KEY, 'HibernateEnabled')[0]
    if v is None:  # nunca mexeram: vale o padrão de fábrica do PC
        v = reg_read(POWER_KEY, 'HibernateEnabledDefault')[0]
    return True if v is None else bool(v)


class Power(Kind):
    """Planos de energia (exportados com powercfg), plano ativo e hibernação.
    Um plano padrão do Windows (ex.: Equilibrado) entra como cópia "Nome (perfil)" no outro PC."""

    def capture(self):
        plans = power_plans()
        out = []
        for g, n, active in plans:
            if g in BUILTIN_PLANS and not active:
                continue
            tmp = temp_pow()
            os.remove(tmp)  # o powercfg cria o arquivo; só o nome único importa
            run_ok([POWERCFG, '/export', tmp, g])
            try:
                with open(tmp, 'rb') as f:
                    out.append({'guid': g, 'name': n, 'builtin': g in BUILTIN_PLANS,
                                'pow': base64.b64encode(f.read()).decode()})
            finally:
                os.remove(tmp)
        active = next((g for g, _, a in plans if a), None)
        return {'plans': out, 'active': active, 'active_name': next((n for g, n, a in plans if a), ''),
                'hibernate': hibernate_on()}

    @staticmethod
    def _local(plan, plans):
        """GUID deste PC que corresponde ao plano do perfil (ou None se ainda não foi importado)."""
        if plan.get('builtin'):
            name = plan_key(plan['name'] + ' (perfil)')
            return next((g for g, n, _ in plans if plan_key(n) == name), None)
        # GUID e nome: outro programa (ou outro perfil) pode ter usado o mesmo GUID para um plano diferente.
        return plan['guid'] if any(g == plan['guid'] and plan_key(n) == plan_key(plan['name'])
                                   for g, n, _ in plans) else None

    def _want_active(self, data, plans):
        p = next((p for p in data.get('plans', []) if p['guid'] == data.get('active')), None)
        if p:
            return self._local(p, plans), p['name'] + (' (perfil)' if p.get('builtin') else ''), True
        g = data.get('active')
        return (g if any(x == g for x, _, _ in plans) else None), data.get('active_name', g), False

    @staticmethod
    def _import(p, tmp):
        """Importa o .pow do plano e devolve o GUID dele neste PC."""
        if p.get('builtin'):
            m = GUID_RX.search(run_ok([POWERCFG, '/import', tmp]))
            if not m:
                raise RuntimeError('o powercfg não informou o plano importado')
            g = m.group(0)
            run_ok([POWERCFG, '/changename', g, p['name'] + ' (perfil)'])
        else:
            g = p['guid']
            run_ok([POWERCFG, '/import', tmp, g])
            run_ok([POWERCFG, '/changename', g, p['name']])
        return g

    def changes(self, data):
        plans = power_plans()
        names = {g: n for g, n, _ in plans}
        active = next((g for g, _, a in plans if a), None)
        out = []
        for p in data.get('plans', []):
            if p.get('pow') and self._local(p, plans) is None:
                out.append(Change('import:' + p['guid'], f'Plano de energia "{p["name"]}"', 'não existe', 'importar'))
        g, name, importable = self._want_active(data, plans)
        # g None e não importável = o plano não existe mais neste PC: aparece como diferença e o "aplicar" avisa.
        if (g or importable or data.get('active')) and g != active:
            out.append(Change('active', 'Plano de energia ativo', names.get(active, '?'), name))
        hib = data.get('hibernate')
        if hib is not None and hib != hibernate_on():
            txt = {True: 'ligada', False: 'desligada'}
            kept = hib is False and hardware()['battery'] and protected(
                'hibernação', 'notebook: sem ela a bateria crítica não hiberna e o trabalho se perde')
            out.append(Change('hibernate', 'Hibernação', txt[hibernate_on()], txt[hib], kept or None))
        return out

    def apply(self, data, keys, say):
        plans = power_plans()
        backup = {'plans': [], 'active': next((g for g, _, a in plans if a), None),
                  'active_name': next((n for g, n, a in plans if a), ''), 'hibernate': hibernate_on()}
        errors = []
        for p in data.get('plans', []):
            if 'import:' + p['guid'] in keys:
                tmp = temp_pow()
                with open(tmp, 'wb') as f:
                    f.write(base64.b64decode(p['pow']))
                try:
                    if not p.get('builtin'):
                        other = next((n for g, n, _ in plans if g == p['guid']), None)
                        if other is not None:
                            raise RuntimeError(f'já existe outro plano com o mesmo código neste PC ("{other}")')
                    self._import(p, tmp)
                    log(f'  POWER plano importado: {p["name"]}')
                except RuntimeError as e:
                    errors.append(f'{p["name"]}: {e}')
                finally:
                    os.remove(tmp)
        if 'active' in keys:
            g, name, _ = self._want_active(data, power_plans())
            try:
                if not g:
                    raise RuntimeError(f'o plano "{name}" não existe mais neste PC')
                run_ok([POWERCFG, '/setactive', g])
                log(f'  POWER plano ativo: {backup["active_name"]} -> {name}')
            except RuntimeError as e:
                errors.append(f'plano ativo: {e}')
        if 'hibernate' in keys:
            try:
                run_ok([POWERCFG, '/hibernate', 'on' if data['hibernate'] else 'off'])
                log(f'  POWER hibernação: {backup["hibernate"]} -> {data["hibernate"]}')
            except RuntimeError as e:
                errors.append(f'hibernação: {e}')
        return backup, errors

    def revert_data(self, prof, snap):
        # Volta o plano ativo (e a hibernação, se o perfil mexe nela); os planos importados ficam na lista.
        back = {'plans': [], 'active': snap.get('active'), 'active_name': snap.get('active_name', '')}
        if 'hibernate' in prof:
            back['hibernate'] = snap.get('hibernate')
        return back


# ------------------------------------------------------------- DNS

TCPIP_IF = r'HKLM\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces'


def adapters():
    """Placas de rede físicas: [{'a': nome, 'g': guid, 'up': conectada}]"""
    return ps_json("Get-NetAdapter -Physical | % { [pscustomobject]@{a=$_.Name; g=[string]$_.InterfaceGuid; "
                   "up=($_.Status -eq 'Up'); w=($_.NdisPhysicalMedium -eq 9)} }")


def static_dns(guid):
    v = reg_read(TCPIP_IF + '\\' + guid, 'NameServer')[0]
    return [s for s in re.split(r'[,\s]+', v or '') if s] or None


def dns_text(servers):
    return ', '.join(servers) if servers else 'automático (do roteador)'


class Dns(Kind):
    def capture(self):
        """'*' = DNS da placa conectada (é o que um perfil aplica em todas as placas);
        'placas' = DNS de cada placa física (é o que a leitura original usa para voltar placa por placa)."""
        all_ = adapters()
        if not all_:
            raise RuntimeError('nenhuma placa de rede física encontrada')
        data = {'placas': {a['a']: static_dns(a['g']) for a in all_}}
        up = [a for a in all_ if a['up']]
        if up:
            data['*'] = static_dns(up[0]['g'])
        return data

    def revert_data(self, prof, snap):
        if 'placas' not in snap:
            return snap  # leituras antigas só tinham o '*'
        back = dict(snap['placas'])
        if isinstance(prof, dict) and prof.get('*'):
            # Placa que não existia na leitura (nova ou renomeada) volta para o DNS automático, mas só se ainda
            # estiver com o DNS que o perfil pôs (um DNS que a pessoa configurou nela fica como está).
            back.update({'*': None, '*se': prof['*']})
        return back

    def changes(self, data):
        out = []
        for a in adapters():
            if a['a'] not in data and '*' not in data:
                continue
            want, cur = data.get(a['a'], data.get('*')), static_dns(a['g'])
            if a['a'] not in data and '*se' in data and cur != data['*se']:
                continue
            if cur != want:
                kept = a['a'] not in data and a.get('w') and data.get('*') and protected(
                    f'DNS da placa "{a["a"]}"', 'Wi-Fi: DNS fixo quebra redes de empresa, escola e hotel')
                out.append(Change(a['a'], f'DNS da placa "{a["a"]}"', dns_text(cur), dns_text(want), kept or None))
        return out

    def apply(self, data, keys, say):
        backup, errors = {}, []
        for a in adapters():
            if a['a'] not in keys:
                continue
            want, cur = data.get(a['a'], data.get('*')), static_dns(a['g'])
            # O nome da placa vai "escapado": [ ] * ? no nome seriam lidos como curinga.
            alias = f'([Management.Automation.WildcardPattern]::Escape({psq(a["a"])}))'
            try:
                if want:
                    ps(f'Set-DnsClientServerAddress -InterfaceAlias {alias} -ServerAddresses '
                       + ','.join(psq(s) for s in want))
                else:
                    ps(f'Set-DnsClientServerAddress -InterfaceAlias {alias} -ResetServerAddresses')
            except RuntimeError as e:
                errors.append(f'{a["a"]}: {e}')
                continue
            backup[a['a']] = cur
            log(f'  DNS  {a["a"]}: {dns_text(cur)} -> {dns_text(want)}')
        if backup:
            run([POWERSHELL, '-NoProfile', '-Command', 'Clear-DnsClientCache'])
        return backup, errors


# ------------------------------------------------------------- dispositivos e placas de rede

class RegPlan(Kind):
    """Base dos tipos que decidem, neste PC, em que chave cada valor do perfil cai (_plan) e depois gravam no
    registro como o Reg."""

    def _plan(self, data):
        """[(chave deste PC, nome, tipo, valor que o perfil quer, rótulo)]"""
        raise NotImplementedError

    def changes(self, data):
        out = []
        for key, name, t, want, label in self._plan(data):
            cur, ct = reg_read(key, name)
            if want is None and cur is None or cur is not None and ct == t and cur == want:
                continue
            out.append(Change(f'{key}\\{name}', label, show(cur), show(want)))
        return out

    def apply(self, data, keys, say):
        backup, errors = [], []
        for key, name, t, want, _ in self._plan(data):
            if f'{key}\\{name}' not in keys:
                continue
            cur, ct = reg_read(key, name)
            try:
                reg_write(key, name, t, want)
            except OSError as e:
                errors.append(f'{key}\\{name}: {e.strerror or e}')
                continue
            except (ValueError, TypeError, OverflowError):   # valor que não cabe no tipo (perfil editado à mão)
                errors.append(f'{key}\\{name}: valor inválido no perfil')
                continue
            backup.append([key, name, ct, enc(cur)])
            log(f'  REG  {key}\\{name}: {show(cur)} -> {show(want)}')
        return backup, errors


ENUM = r'HKLM\SYSTEM\CurrentControlSet\Enum'


def device_name(inst):
    """Nome do dispositivo como no Gerenciador de Dispositivos."""
    for n in ('FriendlyName', 'DeviceDesc'):
        v = reg_read(inst, n)[0]
        if isinstance(v, str) and v:
            return v.rsplit(';', 1)[-1] if v.startswith('@') else v
    return inst.rsplit('\\', 2)[-2]


def cpu_mask_ok(mask):
    """A máscara de processadores (Affinity Policy) pega pelo menos um processador deste PC?"""
    if not isinstance(mask, (bytes, bytearray)):
        return True
    return int.from_bytes(mask, 'little') & ((1 << (os.cpu_count() or 1)) - 1) != 0


class Devices(RegPlan):
    """Valores de cada dispositivo em Enum\\barramento\\modelo\\instância\\subchave. Cada fonte é
    (barramento, subchave, [nomes], chave que precisa existir). O perfil guarda cada instância (a instância muda de PC
    para PC e de porta USB para porta USB): instância que existe neste PC recebe os valores dela; outra instância do
    mesmo modelo recebe os da primeira instância do perfil. Modelo que não existe neste PC é ignorado, e um
    dispositivo sem a "chave que precisa existir" também (ex.: afinidade só onde existe Interrupt Management).
    Uma instância sem nenhum valor entra como [chave, '', None, None], para não receber os valores de outra."""

    def __init__(self, *sources):
        self.sources = sources

    def _split(self, path):
        """(chave do modelo, instância, subchave, [nomes minúsculos], chave que precisa existir) se a chave é deste
        item; senão None."""
        if not path.lower().startswith(ENUM.lower() + '\\'):
            return None
        parts = path[len(ENUM) + 1:].split('\\', 3)
        if len(parts) < 4:
            return None
        for bus, sub, names, need in self.sources:
            if parts[0].lower() == bus.lower() and parts[3].lower() == sub.lower():
                return (f'{ENUM}\\{parts[0]}\\{parts[1]}', parts[2], parts[3], [n.lower() for n in names] + [''],
                        need)
        return None

    def capture(self):
        entries = []
        for bus, sub, names, _ in self.sources:
            for model in reg_subkeys(f'{ENUM}\\{bus}'):
                found = []
                for inst in reg_subkeys(f'{ENUM}\\{bus}\\{model}'):
                    key = f'{ENUM}\\{bus}\\{model}\\{inst}\\{sub}'
                    vals = [[key, n, t, enc(v)] for n in names for v, t in [reg_read(key, n)] if v is not None]
                    found.append(vals or [[key, '', None, None]])
                if any(e[1] for vals in found for e in vals):
                    entries += [e for vals in found for e in vals]
        return entries

    def _targets(self, data):
        """[(chave deste PC, nome do dispositivo, [[nome, tipo, valor]])], uma por instância de cada modelo do perfil."""
        groups = {}   # (modelo, subchave, chave que precisa existir) -> {instância: [[nome, tipo, valor]]}
        for path, name, t, v in data:
            parts = self._split(path)
            if parts and name.lower() in parts[3]:
                model, inst, sub, _, need = parts
                g = groups.setdefault((model, sub, need), {})
                rows = g.setdefault(inst.lower(), [])
                if name:
                    rows.append([name, t, dec(v, t)])
        out = []
        for (model, sub, need), insts in groups.items():
            first = next((rows for rows in insts.values() if rows), [])
            for inst in reg_subkeys(model):
                dev = f'{model}\\{inst}'
                rows = insts.get(inst.lower(), first)
                # Afinidade só com processadores que este PC não tem: o dispositivo nem iniciaria. A política inteira
                # fica de fora (DevicePolicy sem a máscara também não serve).
                if any(n.lower() == 'assignmentsetoverride' and not cpu_mask_ok(v) for n, _, v in rows) \
                        or not reg_exists(f'{dev}\\{need}'):
                    rows = []
                out.append((f'{dev}\\{sub}', device_name(dev), rows))
        return out

    def _plan(self, data):
        return [(key, n, t, v, f'{dev}: {n}') for key, dev, rows in self._targets(data) for n, t, v in rows]

    def revert_data(self, prof, snap):
        """Cada instância volta ao valor da leitura; o que não estava lá não existia e é apagado."""
        before = {(p.lower(), n.lower()): (t, v) for p, n, t, v in snap}
        out = []
        for key, _, rows in self._targets(prof):
            out += [[key, n, *before.get((key.lower(), n.lower()), (None, None))] for n, _, _ in rows] \
                   or [[key, '', None, None]]
        return out


NET_CLASS = r'HKLM\SYSTEM\CurrentControlSet\Control\Class\{4d36e972-e325-11ce-bfc1-08002be10318}'
# Dependem da rede de cada um (endereço MAC, VLAN, velocidade forçada, jumbo frames): nunca são copiados.
NET_SKIP = {'networkaddress', 'vlanid', '*speedduplex', '*jumbopacket'}


class NetCards(RegPlan):
    """Abas "Avançado" e "Gerenciamento de energia" das placas de rede físicas (Gerenciador de Dispositivos).
    O perfil guarda por modelo da placa: placa do mesmo modelo recebe tudo; placa de outro modelo recebe os valores
    da placa que estava conectada, só nas opções que o driver dela também tem e com valores que ele aceita.
    Dados: {'placas': {modelo: [[nome, tipo, valor]]}, '*': [[nome, tipo, valor]] da placa conectada}."""

    @staticmethod
    def cards():
        """[(chave do driver, modelo, conectada)]"""
        up = {a['g'].lower(): a['up'] for a in adapters()}
        out = []
        for sub in reg_subkeys(NET_CLASS):
            key = f'{NET_CLASS}\\{sub}'
            g = reg_read(key, 'NetCfgInstanceId')[0]
            if isinstance(g, str) and g.lower() in up:
                out.append((key, reg_read(key, 'DriverDesc')[0] or sub, up[g.lower()]))
        return out

    @staticmethod
    def _params(key):
        return {p.lower(): p for p in reg_subkeys(key + r'\Ndi\params')}

    def _accepts(self, key, name, value, same_model):
        """A opção existe no driver desta placa e o valor é uma das opções dele (ou está entre o mínimo e o máximo)?"""
        low = name.lower()
        if low in NET_SKIP:
            return False
        if low == 'pnpcapabilities':   # "O computador pode desligar este dispositivo para economizar energia"
            # Só no mesmo modelo: numa placa Wi-Fi de notebook, desligar a economia gasta bateria.
            return same_model and (value is None or isinstance(value, int))
        params = self._params(key)
        if low not in params:
            return False
        if value is None:
            return True
        p = f'{key}\\Ndi\\params\\{params[low]}'
        options = [n for n, _, _ in reg_values(p + r'\enum')]
        if options:
            return str(value) in options
        lo, hi = reg_read(p, 'min')[0], reg_read(p, 'max')[0]
        if lo is None and hi is None:
            return True
        try:
            return (lo is None or int(value) >= int(lo)) and (hi is None or int(value) <= int(hi))
        except (TypeError, ValueError):
            return False

    def capture(self):
        cards = self.cards()
        if not cards:
            raise RuntimeError('nenhuma placa de rede física encontrada')
        placas = {}
        for key, model, _ in cards:
            if model in placas:
                continue
            names = [n for n in self._params(key).values() if n.lower() not in NET_SKIP] + ['PnPCapabilities']
            placas[model] = [[n, t, enc(v)] for n in names for v, t in [reg_read(key, n)] if v is not None]
        up = next((m for _, m, on in cards if on), cards[0][1])
        return {'placas': placas, '*': placas[up]}

    def _rows(self, data):
        """[(chave, modelo, nome, tipo, valor)] que o perfil grava em cada placa deste PC."""
        placas, out = data.get('placas') or {}, []
        for key, model, _ in self.cards():
            for name, t, v in placas.get(model, data.get('*') or []):
                want = dec(v, t)
                ct = reg_read(key, name)[1]
                if model not in placas and want is not None and ct not in (None, t):
                    # Outro modelo: grava no mesmo formato (texto ou número) que o driver desta placa usa.
                    try:
                        if ct == winreg.REG_SZ:
                            want, t = str(want), ct
                        elif ct == winreg.REG_DWORD:
                            want, t = int(want), ct
                        else:
                            continue
                    except (TypeError, ValueError):
                        continue
                if self._accepts(key, name, want, model in placas):
                    out.append((key, model, name, t, want))
        return out

    def _plan(self, data):
        out = []
        for key, model, name, t, want in self._rows(data):
            desc = indirect(reg_read(f'{key}\\Ndi\\params\\{name}', 'ParamDesc')[0] or '')
            out.append((key, name, t, want, f'{model}: {desc} ({name})' if desc else f'{model}: {name}'))
        return out

    def revert_data(self, prof, snap):
        """Volta cada placa ao valor da leitura dela; o que não existia é apagado (o driver volta ao padrão).
        Placa que não existia na leitura fica como está."""
        snap_placas, back = snap.get('placas') or {}, {}
        for _, model, name, _, _ in self._rows(prof):
            if model not in snap_placas:
                continue
            before = {n.lower(): (t, v) for n, t, v in snap_placas[model]}
            rows = back.setdefault(model, [])
            if all(r[0].lower() != name.lower() for r in rows):
                rows.append([name, *before.get(name.lower(), (None, None))])
        return {'placas': back}


# ------------------------------------------------------------- fuso horário

class TimeZone(Kind):
    def capture(self):
        return {'id': run_ok([TZUTIL, '/g']).strip()}

    def changes(self, data):
        cur = run_ok([TZUTIL, '/g']).strip()
        return [] if cur == data['id'] else [Change('tz', 'Fuso horário', cur, data['id'])]

    def apply(self, data, keys, say):
        cur = run_ok([TZUTIL, '/g']).strip()
        run_ok([TZUTIL, '/s', data['id']])
        log(f'  TZ   {cur} -> {data["id"]}')
        return {'id': cur}, []


# ------------------------------------------------------------- boot (bcdedit)

BCD_KEYS = ('disabledynamictick', 'useplatformclock', 'useplatformtick', 'tscsyncpolicy', 'hypervisorlaunchtype',
            'nx', 'x2apicpolicy', 'uselegacyapicmode', 'bootmenupolicy', 'quietboot', 'bootux', 'increaseuserva',
            'linearaddress57', 'vsmlaunchtype', 'isolatedcontext', 'allowedinmemorysettings', 'msi',
            'configaccesspolicy', 'usephysicaldestination', 'usefirmwarepcisettings', 'avoidlowmemory',
            'nolowmem', 'firstmegabytepolicy')


def bcd_now():
    vals = {}
    for line in run_ok([BCDEDIT, '/enum', '{current}']).splitlines():
        m = re.match(r'^([a-z0-9]+)\s{2,}(.+?)\s*$', line, re.I)
        if m and m.group(1).lower() in BCD_KEYS:
            vals[m.group(1).lower()] = m.group(2)
    return vals


class Bcd(Kind):
    def capture(self):
        now = bcd_now()
        return {k: now.get(k) for k in BCD_KEYS}

    @staticmethod
    def _virt(k, now, v):
        # Hipervisor ligado neste PC = alguém usa Hyper-V, WSL 2, Docker, Sandbox ou emulador Android.
        return k in ('hypervisorlaunchtype', 'vsmlaunchtype') and (now.get(k) or '').lower() == 'auto' \
            and (v or '').lower() != 'auto' and protected(f'boot {k}', 'a virtualização está em uso neste PC')

    def changes(self, data):
        now = bcd_now()
        # Só as chaves que o painel conhece: um perfil de fora não pode mandar mudar qualquer coisa do boot.
        return [Change(k, k, now.get(k) or '(padrão)', v or '(padrão)', self._virt(k, now, v) or None)
                for k, v in data.items() if k in BCD_KEYS and (now.get(k) or '').lower() != (v or '').lower()]

    def apply(self, data, keys, say):
        now = bcd_now()
        backup, errors = {}, []
        for k in keys:
            v = data[k]
            args = [BCDEDIT, '/set', '{current}', k, v] if v else [BCDEDIT, '/deletevalue', '{current}', k]
            code, out, err = run(args)
            if code != 0:
                errors.append(f'{k}: {(err or out).strip()}')
                continue
            backup[k] = now.get(k)
            log(f'  BCD  {k}: {now.get(k) or "(padrão)"} -> {v or "(padrão)"}')
        return backup, errors


# ------------------------------------------------------------- recursos opcionais

# O DISM (recursos do Windows, apps guardados na imagem) não aceita duas operações juntas: todo uso dele passa
# por esta trava, então a lista do Debloat, a leitura original e as aplicações podem rodar em qualquer ordem.
DISM_LOCK = threading.Lock()


# Recursos de virtualização: ligados num PC, alguém usa (WSL, Docker, Hyper-V, Sandbox). Nunca são desligados.
VIRT_FEATURES = re.compile(r'Hyper-V|Subsystem-Linux|VirtualMachinePlatform|HypervisorPlatform|Containers', re.I)


def features_now():
    with DISM_LOCK:
        rows = ps_json("Get-WindowsOptionalFeature -Online | % { [pscustomobject]@{n=$_.FeatureName; "
                       "s=[string]$_.State} }")
    return {r['n']: 'Enabled' if r['s'].startswith('Enable') else 'Disabled' for r in rows}


class Features(Kind):
    def capture(self):
        return features_now()

    def changes(self, data):
        cur = features_now()
        txt = {'Enabled': 'ligado', 'Disabled': 'desligado'}
        return [Change(n, n, txt[cur[n]], txt[s], s == 'Disabled' and VIRT_FEATURES.search(n) and protected(
                    f'recurso {n}', 'a virtualização está em uso neste PC') or None)
                for n, s in sorted(data.items()) if n in cur and cur[n] != s]

    def apply(self, data, keys, say):
        cur = features_now()
        backup, errors = {}, []
        for i, n in enumerate(sorted(keys), 1):
            say(f'Recursos do Windows ({i} de {len(keys)}): {n} — pode levar vários minutos, não feche o painel…')
            cmd = ('Enable-WindowsOptionalFeature -All' if data[n] == 'Enabled' else 'Disable-WindowsOptionalFeature')
            if n not in cur:  # o recurso sumiu entre a comparação e a aplicação
                errors.append(f'{n}: o recurso não existe mais')
                continue
            try:
                with DISM_LOCK:   # ligar um recurso pode baixar do Windows Update: até 30 minutos
                    ps(f'{cmd} -Online -FeatureName {psq(n)} -NoRestart -WarningAction SilentlyContinue | Out-Null',
                       timeout=1800)
            except RuntimeError as e:
                errors.append(f'{n}: {e}')
                continue
            backup[n] = cur[n]
            log(f'  FEAT {n}: {cur[n]} -> {data[n]}')
        return backup, errors


# ------------------------------------------------------------- debloat (apps da Store)

# Nunca aparecem no Debloat: sem eles não dá para instalar apps, usar o winget ou abrir a Segurança do Windows.
APPX_KEEP = ('Microsoft.DesktopAppInstaller', 'Microsoft.WindowsStore', 'Microsoft.StorePurchaseApp',
             'Microsoft.SecHealthUI', 'Microsoft.LanguageExperiencePack', 'Microsoft.VCLibs', 'Microsoft.UI.Xaml',
             'Microsoft.NET.', 'Microsoft.Services.Store', 'Microsoft.Windows.', 'Microsoft.AAD.',
             'Microsoft.AccountsControl', 'Microsoft.Win32WebViewHost', 'Microsoft.Advertising.Xaml',
             'windows.', 'Windows.')

# Apps que vêm instalados de fábrica no Windows 10 (22H2, Home/Pro): só eles aparecem no Debloat.
# pacote -> (nome, explicação, recomendado remover?)
ONEDRIVE = '__onedrive'
BLOATWARE = {
    # ---- recomendado remover: quase ninguém usa
    'Microsoft.549981C3F5F10': ('Cortana', 'Assistente de voz da Microsoft.', True),
    'Microsoft.BingWeather': ('Clima', 'Previsão do tempo com notícias e anúncios.', True),
    'Microsoft.GetHelp': ('Obter Ajuda', 'Chat de suporte da Microsoft.', True),
    'Microsoft.Getstarted': ('Dicas', 'Dicas e propagandas do Windows.', True),
    'Microsoft.Microsoft3DViewer': ('Visualizador 3D', 'Abre modelos 3D.', True),
    'Microsoft.MicrosoftOfficeHub': ('Office', 'Atalho para assinar o Microsoft 365.', True),
    'Microsoft.MicrosoftSolitaireCollection': ('Paciência', 'Jogos de cartas com anúncios.', True),
    'Microsoft.MixedReality.Portal': ('Portal de Realidade Misturada', 'Só serve para óculos de realidade virtual.', True),
    'Microsoft.MSPaint': ('Paint 3D', 'Desenho em 3D. O Paint normal continua no Windows.', True),
    'Microsoft.Office.OneNote': ('OneNote', 'Bloco de anotações da Microsoft.', True),
    'Microsoft.People': ('Pessoas', 'Agenda de contatos.', True),
    'Microsoft.SkypeApp': ('Skype', 'Chamadas de vídeo.', True),
    'Microsoft.Wallet': ('Carteira', 'Pagamentos da Microsoft (não funciona no Brasil).', True),
    'Microsoft.WindowsFeedbackHub': ('Hub de Comentários', 'Envia opiniões para a Microsoft.', True),
    'Microsoft.WindowsMaps': ('Mapas', 'Mapas da Microsoft.', True),
    'Microsoft.YourPhone': ('Seu Telefone', 'Liga o celular ao PC.', True),
    'Microsoft.ZuneMusic': ('Groove Música', 'Player de música antigo da Microsoft.', True),
    'Microsoft.XboxApp': ('Xbox Console Companion', 'App antigo do Xbox. O app novo do Xbox é outro.', True),
    # ---- pense antes: têm utilidade para algumas pessoas
    ONEDRIVE: ('OneDrive', 'Nuvem da Microsoft que abre com o Windows. Se você guarda arquivos nele, não tire.', False),
    'Microsoft.ZuneVideo': ('Filmes e TV', 'Player de vídeo padrão. Sem ele, use outro (ex.: VLC).', False),
    'Microsoft.Windows.Photos': ('Fotos', 'Visualizador de imagens padrão. Sem ele, use outro.', False),
    'microsoft.windowscommunicationsapps': ('Email e Calendário', 'Email e agenda do Windows.', False),
    'Microsoft.WindowsAlarms': ('Alarmes e Relógio', 'Alarmes, timer e cronômetro.', False),
    'Microsoft.WindowsCalculator': ('Calculadora', 'A calculadora do Windows.', False),
    'Microsoft.WindowsCamera': ('Câmera', 'Usa a webcam.', False),
    'Microsoft.WindowsSoundRecorder': ('Gravador de Voz', 'Grava áudio do microfone.', False),
    'Microsoft.ScreenSketch': ('Recorte e Esboço', 'Print de parte da tela (Win+Shift+S).', False),
    'Microsoft.MicrosoftStickyNotes': ('Notas Autoadesivas', 'Lembretes na área de trabalho.', False),
    'Microsoft.XboxGamingOverlay': ('Xbox Game Bar', 'Win+G: gravar jogos, ver FPS, chat. Alguns jogos usam.', False),
    'Microsoft.XboxGameOverlay': ('Xbox Game Bar (complemento)', 'Parte da Game Bar.', False),
    'Microsoft.XboxSpeechToTextOverlay': ('Xbox Game Bar (voz para texto)', 'Parte da Game Bar.', False),
    'Microsoft.Xbox.TCUI': ('Xbox (login nos jogos)', 'Jogos da Microsoft Store e do Game Pass precisam.', False),
    'Microsoft.XboxIdentityProvider': ('Xbox (conta)', 'Jogos da Microsoft Store e do Game Pass precisam.', False),
    'Microsoft.HEIFImageExtension': ('Extensão de imagens HEIF', 'Abre fotos .heic de celular.', False),
    'Microsoft.WebpImageExtension': ('Extensão de imagens WebP', 'Abre imagens .webp.', False),
    'Microsoft.VP9VideoExtensions': ('Extensão de vídeo VP9', 'Toca vídeos no formato VP9.', False),
    'Microsoft.WebMediaExtensions': ('Extensões de mídia da Web', 'Toca formatos OGG, Vorbis e Theora.', False),
}


def bloat_info(pkg):
    """(chave do catálogo, (nome, explicação, recomendado)) do pacote, ou (None, None) se não está no catálogo."""
    low = pkg.lower()
    for key, info in BLOATWARE.items():
        if key == pkg or '*' in key and fnmatch.fnmatchcase(low, key.lower()):
            return key, info
    return None, None


def onedrive_setup():
    cands = [os.path.join(WINDIR, d, 'OneDriveSetup.exe') for d in ('SysWOW64', 'Sysnative' if _WOW else 'System32')]
    for base in (os.path.join(LOCAL, 'Microsoft', 'OneDrive'),
                 os.path.join(os.environ.get('ProgramFiles', ''), 'Microsoft OneDrive')):
        try:  # versões novas: ...\OneDrive\<versão>\OneDriveSetup.exe
            cands += [os.path.join(base, v, 'OneDriveSetup.exe') for v in sorted(os.listdir(base), reverse=True)]
        except OSError:
            pass
    return next((p for p in cands if os.path.exists(p)), None)


def onedrive_installed():
    return any(os.path.exists(p) for p in (os.path.join(LOCAL, 'Microsoft', 'OneDrive', 'OneDrive.exe'),
                                           os.path.join(os.environ.get('ProgramFiles', ''), 'Microsoft OneDrive',
                                                        'OneDrive.exe'),
                                           os.path.join(os.environ.get('ProgramFiles(x86)', ''), 'Microsoft OneDrive',
                                                        'OneDrive.exe')))


def bloat_installed():
    """([(pacote, nome, explicação, recomendado ou None se não está no catálogo)] instalados neste PC,
    [nomes do catálogo que não estão neste PC])."""
    names = set(ps_json("Get-AppxPackage | ? { -not $_.IsFramework -and -not $_.NonRemovable -and "
                        "$_.SignatureKind -ne 'System' } | % { $_.Name }"))
    try:  # apps guardados na imagem do Windows para contas novas (precisa de administrador)
        with DISM_LOCK:
            names |= set(ps_json('Get-AppxProvisionedPackage -Online | % { $_.DisplayName }'))
    except RuntimeError:
        pass
    out, found = [], set()
    for n in sorted(names, key=str.lower):
        key, info = bloat_info(n)
        if info:
            out.append((n,) + info)
            found.add(key)
    if onedrive_installed():
        out.append((ONEDRIVE,) + BLOATWARE[ONEDRIVE])
        found.add(ONEDRIVE)
    missing = [key for key in BLOATWARE if key not in found]
    return out, missing


ICON_DIR = os.path.join(DATA_DIR, 'Icones')
# Logos oficiais (da Microsoft Store) de todos os apps do catálogo, embutidos no painel: aparecem mesmo
# com o app já removido do PC.
CATALOG_ICONS = os.path.join(getattr(sys, '_MEIPASS', APP_DIR), 'icones-debloat')

# Ajusta os logos do catálogo ao tamanho da tela e, para os "Outros apps", tira o ícone do pacote (o logo do
# AppxManifest, na melhor variante de tamanho). Tudo vira PNG pequeno em Documentos\PainelSam\Icones.
# App sem ícone nenhum ganha um quadradinho com a inicial.
_ICON_PS = r'''
Add-Type -AssemblyName System.Drawing
$out = __OUT__; $size = __SIZE__
$req = Get-Content -LiteralPath (Join-Path $out 'pedido.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$want = @($req.want); $mono = @($req.mono); $resize = @($req.resize)
function Save-Icon($img, $file) {
  $bmp = New-Object Drawing.Bitmap $size, $size
  $g = [Drawing.Graphics]::FromImage($bmp)
  $g.InterpolationMode = 'HighQualityBicubic'; $g.SmoothingMode = 'HighQuality'; $g.PixelOffsetMode = 'HighQuality'
  $g.DrawImage($img, 0, 0, $size, $size); $g.Dispose()
  $bmp.Save($file, [Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
}
foreach ($x in $resize) {
  $file = Join-Path $out ($x[1] + '.png')
  if (-not (Test-Path -LiteralPath $file)) {
    try { $img = [Drawing.Image]::FromFile($x[0]); Save-Icon $img $file; $img.Dispose() } catch {} }
}
$pk = @{}
$list = @(Get-AppxPackage)
try { $list += @(Get-AppxPackage -AllUsers) } catch {}
foreach ($p in $list) { if ($p.InstallLocation -and -not $pk.ContainsKey($p.Name)) { $pk[$p.Name] = $p.InstallLocation } }
try { foreach ($p in Get-AppxProvisionedPackage -Online) {
  if ($p.InstallLocation -and -not $pk.ContainsKey($p.DisplayName)) {
    $pk[$p.DisplayName] = Split-Path ([Environment]::ExpandEnvironmentVariables($p.InstallLocation)) } } } catch {}
foreach ($name in $want) {
  $file = Join-Path $out ($name + '.png')
  if (Test-Path -LiteralPath $file) { continue }
  try {
    if ($name -eq '__onedrive') {
      $exe = @("$env:LOCALAPPDATA\Microsoft\OneDrive\OneDrive.exe", "$env:ProgramFiles\Microsoft OneDrive\OneDrive.exe",
               "${env:ProgramFiles(x86)}\Microsoft OneDrive\OneDrive.exe") | ? { Test-Path -LiteralPath $_ } | select -First 1
      if ($exe) { $ico = [Drawing.Icon]::ExtractAssociatedIcon($exe); $b = $ico.ToBitmap(); Save-Icon $b $file; $b.Dispose() }
      continue
    }
    $dir = $pk[$name]; if (-not $dir) { continue }
    $m = [xml](Get-Content -LiteralPath (Join-Path $dir 'AppxManifest.xml') -Raw -Encoding UTF8)
    $logo = $null
    foreach ($a in @($m.Package.Applications.Application)) {
      if ($a.VisualElements.Square44x44Logo) { $logo = $a.VisualElements.Square44x44Logo; break } }
    if (-not $logo) { $logo = $m.Package.Properties.Logo }
    if (-not $logo) { continue }
    $base = Join-Path $dir $logo
    $stem = [IO.Path]::GetFileNameWithoutExtension($base); $ext = [IO.Path]::GetExtension($base)
    $best = Get-ChildItem -LiteralPath (Split-Path $base) -Filter ($stem + '*' + $ext) -ErrorAction SilentlyContinue |
      ? { $_.Name -notmatch 'contrast|lightunplated' } | sort {
        if ($_.Name -match 'targetsize-(\d+)') { $(if ($_.Name -match 'unplated') { 0 } else { 1 }) + [math]::Abs([int]$matches[1] - 32) / 1000 }
        elseif ($_.Name -match 'scale-(\d+)') { 2 + [math]::Abs([int]$matches[1] - 100) / 1000 }
        else { 3 } } | select -First 1
    if (-not $best) { continue }
    $img = [Drawing.Image]::FromFile($best.FullName); Save-Icon $img $file; $img.Dispose()
  } catch {}
}
foreach ($x in $mono) {
  $file = Join-Path $out ($x[0] + '.png')
  if (Test-Path -LiteralPath $file) { continue }
  $bmp = New-Object Drawing.Bitmap $size, $size
  $g = [Drawing.Graphics]::FromImage($bmp)
  $g.SmoothingMode = 'AntiAlias'; $g.TextRenderingHint = 'AntiAliasGridFit'
  $r = $size / 4; $w = $size - 1
  $path = New-Object Drawing.Drawing2D.GraphicsPath
  $path.AddArc(0, 0, $r * 2, $r * 2, 180, 90); $path.AddArc($w - $r * 2, 0, $r * 2, $r * 2, 270, 90)
  $path.AddArc($w - $r * 2, $w - $r * 2, $r * 2, $r * 2, 0, 90); $path.AddArc(0, $w - $r * 2, $r * 2, $r * 2, 90, 90)
  $path.CloseFigure()
  $g.FillPath((New-Object Drawing.SolidBrush ([Drawing.Color]::FromArgb(42, 42, 42))), $path)
  $font = New-Object Drawing.Font 'Segoe UI', ($size * 0.5), ([Drawing.FontStyle]::Bold), ([Drawing.GraphicsUnit]::Pixel)
  $sf = New-Object Drawing.StringFormat; $sf.Alignment = 'Center'; $sf.LineAlignment = 'Center'
  $g.DrawString($x[1], $font, (New-Object Drawing.SolidBrush ([Drawing.Color]::FromArgb(207, 202, 195))),
                (New-Object Drawing.RectangleF 0, 0, $size, $size), $sf)
  $g.Dispose(); $bmp.Save($file, [Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
}
'''


def icon_file(name):
    """Nome de arquivo seguro para o ícone (as chaves do catálogo têm * e outros caracteres)."""
    return re.sub(r'[^A-Za-z0-9._-]', '_', name)


def bloat_icons(apps, missing, size):
    """{pacote ou chave do catálogo: caminho do PNG}. Apps do catálogo usam o logo da pasta icones-debloat, se ela
    existir (a versão publicada não traz logos de terceiros); os outros, o ícone tirado do pacote deste PC, ou a inicial
    do nome."""
    folder = os.path.join(ICON_DIR, str(size))
    catalog = {}   # pacote ou chave -> chave do catálogo
    for pkg in [a[0] for a in apps] + list(missing):
        key = bloat_info(pkg)[0]
        if key and os.path.exists(os.path.join(CATALOG_ICONS, icon_file(key) + '.png')):
            catalog[pkg] = key
    others = [a for a in apps if a[0] not in catalog]
    request = {'want': [a[0] for a in others],
               'mono': [['mono_' + icon_file(n), n[:1].upper()]
                        for n in sorted({a[1] for a in others}
                                        | {BLOATWARE[k][0] for k in missing if k not in catalog and k in BLOATWARE})],
               'resize': [[os.path.join(CATALOG_ICONS, icon_file(k) + '.png'), 'loja_' + icon_file(k)]
                          for k in sorted(set(catalog.values()))]}
    # O script também lê os apps da imagem do Windows (DISM); e assim só uma lista por vez grava o pedido.json.
    with DISM_LOCK:
        try:
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, 'pedido.json'), 'w', encoding='utf-8') as f:
                json.dump(request, f)
            ps(_ICON_PS.replace('__OUT__', psq(folder)).replace('__SIZE__', str(size)))
        except (OSError, RuntimeError) as e:
            log(f'Ícones do debloat: {e}')
    icons = {pkg: os.path.join(folder, 'loja_' + icon_file(key) + '.png') for pkg, key in catalog.items()}
    for pkg, name, *_ in others:
        src = os.path.join(folder, pkg + '.png')
        icons[pkg] = src if os.path.exists(src) else os.path.join(folder, 'mono_' + icon_file(name) + '.png')
    for key in missing:   # app já removido sem logo na pasta icones-debloat: a inicial do nome
        icons.setdefault(key, os.path.join(folder, 'mono_' + icon_file(BLOATWARE[key][0]) + '.png'))
    return icons


# A maioria dos apps da Store vem em pacote agrupado (bundle): no Windows 10, tirar só o pacote principal com
# -AllUsers dá "Falha na remoção" (0x80073CFA). Então: primeiro o bundle, depois o que sobrar; se não der para
# todas as contas, tira pelo menos desta. Erro só se o app continuar instalado aqui ou na imagem do Windows
# (sem sair da imagem ele volta em contas novas, e a pessoa precisa saber).
_REMOVE_APPX_PS = r'''
$n = __NAME__; $erros = @()
foreach ($tipo in 'Bundle', 'Main') {
  foreach ($p in @(Get-AppxPackage -AllUsers -PackageTypeFilter $tipo -Name $n)) {
    try { Remove-AppxPackage -Package $p.PackageFullName -AllUsers -ErrorAction Stop }
    catch {
      try { Remove-AppxPackage -Package $p.PackageFullName -ErrorAction Stop } catch { $erros += $_.Exception.Message }
    }
  }
}
try { Get-AppxProvisionedPackage -Online | ? DisplayName -eq $n | Remove-AppxProvisionedPackage -Online -ErrorAction Stop | Out-Null }
catch { $erros += 'imagem do Windows: ' + $_.Exception.Message }
$ficou = @(Get-AppxPackage -Name $n).Count -gt 0
$imagem = @(Get-AppxProvisionedPackage -Online | ? DisplayName -eq $n).Count -gt 0
if ($ficou -or $imagem) {
  $onde = $(if ($ficou) { 'continua instalado' } else { 'continua guardado na imagem do Windows (volta em contas novas)' })
  throw ($onde + $(if ($erros) { ': ' + ($erros | Select-Object -Last 1) } else { '' }))
}
'''


def remove_appx(names, say=lambda s: None):
    """Remove apps da Store de todos os usuários e da imagem do Windows (não voltam em contas novas).
    O OneDrive (que não é app da Store) sai pelo desinstalador dele."""
    errors = []
    for n in names:
        label = (bloat_info(n)[1] or (n,))[0]
        say(f'Removendo {label}…')
        try:
            if n == ONEDRIVE:
                setup = onedrive_setup()
                if not setup:
                    raise RuntimeError('desinstalador do OneDrive não encontrado')
                run([os.path.join(SYS32, 'taskkill.exe'), '/f', '/im', 'OneDrive.exe'])
                run_ok([setup, '/uninstall'])
            else:
                with DISM_LOCK:
                    ps(_REMOVE_APPX_PS.replace('__NAME__', psq(n)))
            log(f'  APPX removido: {n}')
        except RuntimeError as e:
            errors.append(f'{label}: {e}')
    return errors

# ============================================================== catálogo

class Item:
    def __init__(self, id, cat, title, desc, kind, restart=None, slow=False):
        self.id, self.cat, self.title, self.desc, self.kind = id, cat, title, desc, kind
        self.restart = restart    # None, 'logoff' ou 'reboot'
        self.slow = slow          # demora (recursos do Windows)
        self.builtin = None       # dados próprios do painel (funciona sem perfil), ex.: o plano Sam - Power
        self.win10 = None         # o que desta opção não existe no Windows 11 (aparece só num PC com Windows 11)


def windows_build():
    try:
        return int(reg_read(r'HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion', 'CurrentBuild')[0] or 0)
    except (TypeError, ValueError):
        return 0


# O painel e o perfil SamPowerPlan foram feitos no Windows 10. No Windows 11 (build 22000 em diante) as opções
# marcadas com win10 avisam o que não tem efeito.
IS_WIN11 = windows_build() >= 22000


def keep_hags(name, cur, want):
    """NVIDIA com HAGS ligado: o Frame Generation (DLSS 3) precisa dele."""
    return name.lower() == 'hwschmode' and cur == 2 and want != 2 and hardware()['nvidia'] \
        and protected('HAGS', 'placa NVIDIA: o Frame Generation precisa do HAGS')


def keep_vbs(name, cur, want):
    """Integridade de memória / VBS ligados neste PC (WSL, Sandbox e alguns antitrapaça usam)."""
    return name.lower() in ('enablevirtualizationbasedsecurity', 'enabled') and cur == 1 and want != 1 \
        and protected('Integridade de memória (VBS/HVCI)', 'está ligada neste PC')


CV = r'Software\Microsoft\Windows\CurrentVersion'
ADV = rf'HKCU\{CV}\Explorer\Advanced'
DESK = r'HKCU\Control Panel\Desktop'
MOUSE = r'HKCU\Control Panel\Mouse'
ACC = r'HKCU\Control Panel\Accessibility'
DWM = r'HKCU\Software\Microsoft\Windows\DWM'
SEARCH = rf'HKCU\{CV}\Search'
POL = r'HKLM\SOFTWARE\Policies\Microsoft'
HKLM_POL = r'HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies'
MM = r'HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management'
MMCSS = r'HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Multimedia\SystemProfile'
SESSION = r'HKLM\SYSTEM\CurrentControlSet\Control\Session Manager'
KERNEL = SESSION + r'\kernel'
EXECUTIVE = SESSION + r'\Executive'
IRQ = r'Device Parameters\Interrupt Management'
USB_POWER = ['EnhancedPowerManagementEnabled', 'AllowIdleIrpInD3', 'SelectiveSuspendEnabled', 'SelectiveSuspendOn',
             'DeviceSelectiveSuspended']
INPUT_DRIVERS = ('mouclass', 'kbdclass', 'mouhid', 'kbdhid')
STORPORT_POWER = ['EnableIdlePowerManagement', 'DisableIdlePowerManagement', 'DisableD3Cold',
                  'DisableRuntimePowerManagement']
# Políticas que um perfil NUNCA grava, nem se vier nele: um perfil de outra pessoa poderia rodar programas a cada
# logon, instalar .msi como SYSTEM, desligar o antivírus, liberar scripts do PowerShell ou o acesso remoto.
DANGEROUS_POL = {
    'HKLM': [POL + s for s in (r'\Windows\Installer', r'\Windows Defender', r'\Windows Advanced Threat Protection',
                               r'\Windows\PowerShell', r'\Windows\SrpV2', r'\Windows\System\Scripts',
                               r'\Windows\WinRM\Service\AllowBasic', r'\Windows\WinRM\Service\AllowUnencryptedTraffic',
                               r'\Windows\WinRM\Service\AllowAutoConfig', r'\Windows\WinRM\Client',
                               r'\Windows\DeviceGuard', r'\Windows\Sandbox', r'\SystemCertificates')],
    'HKCU': [r'HKCU\Software\Policies\Microsoft' + s for s in (r'\Windows\Installer', r'\Windows\PowerShell',
                                                               r'\Windows\System\Scripts', r'\Windows\SrpV2')],
    'HKLM_POL': [HKLM_POL + s for s in (r'\Explorer\Run', r'\Explorer\RunOnce', r'\System\Scripts',
                                         r'\Associations', r'\System\Shell')],
}
UAC_NAMES = ('ConsentPromptBehaviorAdmin', 'ConsentPromptBehaviorUser', 'PromptOnSecureDesktop', 'EnableLUA',
             'EnableInstallerDetection', 'EnableSecureUIAPaths', 'EnableVirtualization', 'ValidateAdminCodeSignatures',
             'FilterAdministratorToken')

CATEGORIES = [
    ('inicio', 'Início', 'Deixe este Windows igual ao perfil com um clique, ou ligue opção por opção nas seções do menu à esquerda.'),
    ('perfis', 'Perfis', 'Os perfis ficam na pasta Documentos\\PainelSam\\Perfis. Escolha qual usar, capture este PC ou '
                         'importe um perfil.'),
    ('aparencia', 'Aparência', 'Tema, cores, efeitos visuais e ícones da área de trabalho.'),
    ('barra', 'Barra e Iniciar', 'Botões da barra de tarefas, busca, menu Iniciar e notificações.'),
    ('explorer', 'Explorador', 'Como pastas e arquivos aparecem no Explorador de Arquivos.'),
    ('entrada', 'Mouse e teclado', 'Velocidade e aceleração do mouse, repetição de teclas, teclas de aderência, '
                                   'drivers de entrada e economia de energia do USB.'),
    ('privacidade', 'Privacidade', 'Telemetria, anúncios, sugestões, apps em segundo plano e permissões dos apps.'),
    ('jogos', 'Jogos e desempenho', 'Game Bar, agendamento da placa de vídeo, prioridade de CPU e multimídia, kernel '
                                    'e interrupções dos dispositivos.'),
    ('sistema', 'Sistema', 'Memória, disco, tempos de desligamento, Windows Update e região.'),
    ('seguranca', 'Segurança', 'UAC, proteções do processador e acesso remoto.'),
    ('energia', 'Energia', 'Planos de energia e hibernação.'),
    ('servicos', 'Serviços e tarefas', 'Como cada serviço do Windows inicia e quais tarefas agendadas ficam desligadas.'),
    ('rede', 'Rede', 'DNS, ajustes de TCP e opções da placa de rede.'),
    ('avancado', 'Boot e recursos', 'Opções de inicialização (bcdedit) e recursos opcionais do Windows.'),
    ('debloat', 'Debloat', 'Apps que já vêm com o Windows 10. Marque o que quer tirar e clique em "Remover '
                           'selecionados". Nada é removido sem você escolher — nem pelo perfil.'),
]

ITEMS = [
    # ---------------------------------------------------------- aparência
    Item('tema', 'aparencia', 'Tema e cor de destaque',
         'Modo escuro/claro do Windows e dos apps, transparência e cor de destaque.',
         Reg(('v', rf'HKCU\{CV}\Themes\Personalize',
              ['AppsUseLightTheme', 'SystemUsesLightTheme', 'EnableTransparency', 'ColorPrevalence']),
             ('v', DWM, ['AccentColor', 'ColorizationColor', 'ColorizationAfterglow', 'ColorPrevalence',
                         'EnableWindowColorization']),
             ('k', rf'HKCU\{CV}\Explorer\Accent', 0, None)), restart='logoff'),
    Item('efeitos', 'aparencia', 'Efeitos visuais',
         'Animações, sombras, conteúdo da janela ao arrastar, suavização de fonte e atraso dos menus.',
         Reg(('v', rf'HKCU\{CV}\Explorer\VisualEffects', ['VisualFXSetting']),
             ('v', DESK, ['UserPreferencesMask', 'DragFullWindows', 'FontSmoothing', 'FontSmoothingType',
                          'MenuShowDelay']),
             ('v', DESK + r'\WindowMetrics', ['MinAnimate']),
             ('v', ADV, ['TaskbarAnimations', 'ListviewAlphaSelect', 'ListviewShadow', 'IconsOnly']),
             ('v', DWM, ['EnableAeroPeek', 'AlwaysHibernateThumbnails'])), restart='logoff'),
    Item('icones', 'aparencia', 'Ícones da área de trabalho',
         'Quais ícones do sistema aparecem na área de trabalho (Este Computador, Lixeira, Rede…).',
         Reg(('k', rf'HKCU\{CV}\Explorer\HideDesktopIcons', None, None)), restart='logoff'),

    # ---------------------------------------------------------- barra de tarefas e Iniciar
    Item('barra', 'barra', 'Botões da barra de tarefas',
         'Caixa de busca, Visão de Tarefas, Cortana, Notícias e Interesses, Pessoas, Windows Ink e barra em vários '
         'monitores.',
         Reg(('v', SEARCH, ['SearchboxTaskbarMode']),
             ('v', ADV, ['ShowTaskViewButton', 'ShowCortanaButton', 'TaskbarGlomLevel', 'TaskbarSmallIcons',
                         'MMTaskbarEnabled', 'MMTaskbarMode', 'MMTaskbarGlomLevel', 'TaskbarSizeMove',
                         'StoreAppsOnTaskbar', 'ShowCopilotButton']),
             ('v', rf'HKCU\{CV}\Feeds', ['ShellFeedsTaskbarViewMode']),
             ('v', ADV + r'\People', ['PeopleBand']),
             ('v', rf'HKCU\{CV}\PenWorkspace', ['PenWorkspaceButtonDesiredVisibility'])), restart='logoff'),
    Item('iniciar', 'barra', 'Menu Iniciar',
         'Apps recentes e mais usados, documentos recentes, aviso de apps novos e dicas.',
         Reg(('v', ADV, ['Start_TrackProgs', 'Start_TrackDocs', 'Start_NotifyNewApps', 'Start_SearchFiles',
                         'Start_ShowHelp', 'NoStartMenuHelp'])), restart='logoff'),
    Item('busca', 'barra', 'Busca do Windows',
         'Resultados do Bing, Cortana, histórico de busca e uso de localização na busca.',
         Reg(('v', SEARCH, ['BingSearchEnabled', 'CortanaConsent', 'AllowSearchToUseLocation', 'HistoryViewEnabled',
                            'DeviceHistoryEnabled']),
             ('v', rf'HKCU\{CV}\SearchSettings', ['IsDeviceSearchHistoryEnabled', 'IsAADCloudSearchEnabled',
                                                  'IsMSACloudSearchEnabled', 'SafeSearchMode'])), restart='logoff'),
    Item('notificacoes', 'barra', 'Notificações',
         'Notificações ligadas ou não, som e notificações na tela de bloqueio.',
         Reg(('v', rf'HKCU\{CV}\Notifications\Settings',
              ['NOC_GLOBAL_SETTING_TOASTS_ENABLED', 'NOC_GLOBAL_SETTING_ALLOW_NOTIFICATION_SOUND',
               'NOC_GLOBAL_SETTING_ALLOW_TOASTS_ABOVE_LOCK', 'NOC_GLOBAL_SETTING_ALLOW_CRITICAL_TOASTS_ABOVE_LOCK']),
             ('v', rf'HKCU\{CV}\PushNotifications', ['ToastEnabled', 'LockScreenToastEnabled']),
             ('v', r'HKCU\Software\Microsoft\Multimedia\Audio', ['UserDuckingPreference'])), restart='logoff'),
    Item('explorer-sistema', 'barra', 'Menu Energia, Este Computador e menu de contexto',
         'Suspender, Hibernar e Bloquear no menu Energia, pastas que aparecem em "Este Computador", itens bloqueados '
         'no botão direito (ex.: "Compartilhar"), atalho do Edge na área de trabalho e pastas fixadas no Iniciar.',
         Reg(('v', rf'HKLM\{CV}\Explorer\FlyoutMenuSettings', ['ShowSleepOption', 'ShowHibernateOption',
                                                              'ShowLockOption']),
             ('v', rf'HKLM\{CV}\Explorer', ['DisableEdgeDesktopShortcutCreation']),
             ('k', rf'HKLM\{CV}\Explorer\FolderDescriptions', 2, ['ThisPCPolicy']),
             ('k', rf'HKLM\{CV}\Shell Extensions\Blocked', 0, None),
             ('k', r'HKLM\SOFTWARE\Microsoft\PolicyManager\current\device\Start', 0, None)), restart='logoff'),

    # ---------------------------------------------------------- explorador
    Item('explorer', 'explorer', 'Opções de pasta',
         'Extensões de arquivo, arquivos ocultos, abrir em "Este Computador", recentes no Acesso rápido, '
         'confirmação ao apagar, "- Atalho" no nome dos atalhos e detalhes ao copiar.',
         Reg(('v', ADV, ['LaunchTo', 'HideFileExt', 'Hidden', 'ShowSuperHidden', 'SharingWizardOn', 'AutoCheckSelect',
                         'NavPaneShowAllFolders', 'NavPaneExpandToCurrentFolder', 'ShowSyncProviderNotifications',
                         'ShowStatusBar', 'ShowInfoTip', 'ShowCompColor', 'SeparateProcess',
                         'DontUsePowerShellOnWinX', 'DisallowShaking', 'ShowTypeOverlay', 'HideDrivesWithNoMedia']),
             ('v', rf'HKCU\{CV}\Explorer', ['ShowRecent', 'ShowFrequent', 'link']),
             ('v', rf'HKCU\{CV}\Explorer\CabinetState', ['FullPath']),
             ('v', rf'HKCU\{CV}\Explorer\OperationStatusManager', ['EnthusiastMode']),
             ('v', rf'HKCU\{CV}\Policies\Explorer', ['ConfirmFileDelete'])), restart='logoff'),

    # ---------------------------------------------------------- mouse e teclado
    Item('mouse', 'entrada', 'Mouse',
         'Velocidade do ponteiro, aceleração ("aumentar precisão"), duplo clique, rolagem da roda e rastro.',
         Reg(('v', MOUSE, ['MouseSpeed', 'MouseThreshold1', 'MouseThreshold2', 'MouseSensitivity', 'SmoothMouseXCurve',
                           'SmoothMouseYCurve', 'DoubleClickSpeed', 'MouseHoverTime', 'MouseTrails',
                           'SnapToDefaultButton', 'SwapMouseButtons', 'ActiveWindowTracking']),
             ('v', DESK, ['WheelScrollLines', 'WheelScrollChars', 'MouseWheelRouting'])), restart='logoff'),
    Item('teclado', 'entrada', 'Teclado',
         'Atraso e velocidade de repetição das teclas, Num Lock ao ligar, piscar do cursor e tecla Print Screen.',
         Reg(('v', r'HKCU\Control Panel\Keyboard', ['KeyboardDelay', 'KeyboardSpeed', 'InitialKeyboardIndicators',
                                                    'PrintScreenKeyForSnippingEnabled']),
             ('v', DESK, ['CursorBlinkRate']),
             ('v', r'HKCU\Keyboard Layout\Toggle', ['HotKey', 'Language Hotkey', 'Layout Hotkey'])),
         restart='logoff'),
    Item('acessibilidade', 'entrada', 'Teclas de aderência e filtragem',
         'Atalhos que abrem Teclas de Aderência (Shift 5x), Alternância e Filtragem — o incômodo no meio do jogo.',
         Reg(('v', ACC + r'\StickyKeys', ['Flags']), ('v', ACC + r'\ToggleKeys', ['Flags']),
             ('v', ACC + r'\Keyboard Response', ['Flags']), ('v', ACC + r'\MouseKeys', ['Flags'])), restart='logoff'),
    Item('buffer', 'entrada', 'Fila de dados do mouse e teclado',
         'Tamanho da fila de entrada dos drivers de mouse e teclado.',
         Reg(('v', r'HKLM\SYSTEM\CurrentControlSet\Services\mouclass\Parameters', ['MouseDataQueueSize']),
             ('v', r'HKLM\SYSTEM\CurrentControlSet\Services\kbdclass\Parameters', ['KeyboardDataQueueSize'])),
         restart='reboot'),
    Item('drivers-entrada', 'entrada', 'Drivers de mouse e teclado',
         'Os outros parâmetros dos drivers do Windows para mouse e teclado USB (HID) e PS/2: prioridade das threads, '
         'taxa de amostragem e tentativas de leitura do PS/2.',
         Reg(*[('k', f'{SVC_ROOT}\\{d}\\Parameters', 0, None) for d in INPUT_DRIVERS],
             ('v', SVC_ROOT + r'\i8042prt\Parameters',
              ['PollingIterations', 'PollingIterationsMaximum', 'ResendIterations', 'SampleRate', 'MouseResolution',
               'MouseSynchIn100ns', 'MouseDataQueueSize', 'KeyboardDataQueueSize']),
             exclude=[f'{SVC_ROOT}\\{d}\\Parameters\\{n}' for d in INPUT_DRIVERS
                      for n in ('MouseDataQueueSize', 'KeyboardDataQueueSize', 'WppRecorder_TraceGuid')]),
         restart='reboot'),
    Item('usb-energia', 'entrada', 'Economia de energia do USB',
         'Suspensão seletiva e "O computador pode desligar este dispositivo para economizar energia" dos '
         'dispositivos USB e HID (mouse, teclado, headset) e dos controladores e hubs USB. Vale para os dispositivos '
         'do mesmo modelo.',
         Devices(*[(bus, 'Device Parameters', USB_POWER, 'Device Parameters') for bus in ('USB', 'HID')],
                 *[(bus, r'Device Parameters\WDF', ['IdleInWorkingState'], r'Device Parameters\WDF')
                   for bus in ('USB', 'HID', 'PCI')]),
         restart='reboot'),

    # ---------------------------------------------------------- privacidade
    Item('pol-maquina', 'privacidade', 'Políticas do computador',
         'Todas as políticas (gpedit) da Microsoft: telemetria, Cortana, Copilot, OneDrive, Game DVR, localização, '
         'relatório de erros, Notícias, sincronização, anúncios…',
         Reg(('k', POL, None, None),
             exclude=[POL + r'\Windows\WindowsUpdate', POL + r'\Windows\DeliveryOptimization',
                      POL + r'\Windows\DriverSearching', POL + r'\MRT', POL + r'\WindowsStore',
                      POL + r'\Windows\Explorer\StartLayoutFile', POL + r'\Windows\Explorer\LockedStartLayout',
                      POL + r'\SystemCertificates', POL + r'\Cryptography', POL + r'\TPM', POL + r'\Windows\Appx',
                      POL + r'\Windows\WcmSvc', POL + r'\Windows\safer', POL + r'\Windows NT\Terminal Services',
                      POL + r'\Windows NT\Windows File Protection'] + DANGEROUS_POL['HKLM']), restart='reboot'),
    Item('pol-usuario', 'privacidade', 'Políticas do usuário',
         'Políticas da sua conta: Spotlight, Central de Ações, sugestões na busca, notificações de blocos…',
         Reg(('k', r'HKCU\Software\Policies\Microsoft', None, None), exclude=DANGEROUS_POL['HKCU']), restart='logoff'),
    Item('pol-sistema', 'privacidade', 'Políticas do sistema',
         'Telemetria, páginas escondidas das Configurações, "Reunir agora", reprodução automática, animação do '
         'primeiro logon e outras restrições.',
         Reg(('k', HKLM_POL, None, None),
             exclude=[HKLM_POL + r'\System\UIPI', HKLM_POL + r'\Servicing', HKLM_POL + r'\System\legalnoticecaption',
                      HKLM_POL + r'\System\legalnoticetext'] + [HKLM_POL + '\\System\\' + n for n in UAC_NAMES]
                     + DANGEROUS_POL['HKLM_POL']),
         restart='reboot'),
    Item('sugestoes', 'privacidade', 'Sugestões, anúncios e dicas',
         'Apps instalados sozinhos, sugestões no Iniciar, dicas, ID de anúncio, Spotlight na tela de bloqueio e '
         'pedidos de feedback.',
         Reg(('k', rf'HKCU\{CV}\ContentDeliveryManager', 0, None),
             ('v', rf'HKCU\{CV}\AdvertisingInfo', ['Enabled']),
             ('v', rf'HKCU\{CV}\Privacy', ['TailoredExperiencesWithDiagnosticDataEnabled']),
             ('v', r'HKCU\Software\Microsoft\Siuf\Rules', ['NumberOfSIUFInPeriod', 'PeriodInNanoSeconds']),
             ('v', rf'HKCU\{CV}\UserProfileEngagement', ['ScoobeSystemSettingEnabled']),
             exclude=[rf'HKCU\{CV}\ContentDeliveryManager\IdentityProvider']), restart='logoff'),
    Item('digitacao', 'privacidade', 'Escrita à mão e digitação',
         'Envio do que você digita e escreve para melhorar o reconhecimento.',
         Reg(('v', r'HKCU\Software\Microsoft\Input\TIPC', ['Enabled']),
             ('v', r'HKCU\Software\Microsoft\InputPersonalization', ['RestrictImplicitInkCollection',
                                                                     'RestrictImplicitTextCollection']),
             ('v', r'HKCU\Software\Microsoft\InputPersonalization\TrainedDataStore', ['HarvestContacts']),
             ('v', r'HKCU\Software\Microsoft\Personalization\Settings', ['AcceptedPrivacyPolicy']),
             ('v', r'HKCU\Software\Microsoft\Input\Settings', ['InsightsEnabled']),
             ('v', r'HKCU\Software\Microsoft\TabletTip\1.7', ['EnableAutocorrection', 'EnableSpellchecking']))),
    Item('segundo-plano', 'privacidade', 'Apps em segundo plano e dispositivos próximos',
         'Apps da Store rodando em segundo plano e compartilhamento com dispositivos próximos.',
         Reg(('v', rf'HKCU\{CV}\BackgroundAccessApplications', ['GlobalUserDisabled']),
             ('v', SEARCH, ['BackgroundAppGlobalToggle']),
             ('v', rf'HKCU\{CV}\CDP', ['CdpSessionUserAuthzPolicy', 'NearShareChannelUserAuthzPolicy',
                                       'RomeSdkChannelUserAuthzPolicy'])), restart='logoff'),
    Item('permissoes', 'privacidade', 'Permissões dos apps',
         'Acesso a localização, câmera, microfone, contatos, calendário etc. (Configurações > Privacidade).',
         Reg(('k', r'HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore', 1, ['Value']),
             ('k', rf'HKCU\{CV}\CapabilityAccessManager\ConsentStore', 1, ['Value']),
             ('v', rf'HKCU\{CV}\DeviceAccess\Global\LooselyCoupled', ['Value']),
             ('v', rf'HKCU\{CV}\DeviceAccess\Global\{{52079E78-A92B-413F-B213-E8FE35712E72}}', ['Value']))),

    # ---------------------------------------------------------- jogos
    Item('gamebar', 'jogos', 'Game Bar, Modo de Jogo e gravação',
         'Modo de Jogo, Xbox Game Bar, gravação em segundo plano (Game DVR) e otimização de tela cheia.',
         Reg(('v', r'HKCU\Software\Microsoft\GameBar', ['AutoGameModeEnabled', 'AllowAutoGameMode',
                                                        'UseNexusForGameBarEnabled', 'ShowStartupPanel']),
             ('v', r'HKCU\System\GameConfigStore', ['GameDVR_Enabled', 'GameDVR_FSEBehaviorMode', 'GameDVR_FSEBehavior',
                                                    'GameDVR_HonorUserFSEBehaviorMode',
                                                    'GameDVR_DXGIHonorFSEWindowsCompatible',
                                                    'GameDVR_EFSEFeatureFlags']),
             ('v', rf'HKCU\{CV}\GameDVR', ['AppCaptureEnabled', 'AudioCaptureEnabled', 'HistoricalCaptureEnabled'])),
         restart='logoff'),
    Item('gpu', 'jogos', 'Placa de vídeo',
         'Agendamento de GPU acelerado por hardware (HAGS), otimizações para jogos em janela e MPO.',
         Reg(('v', r'HKLM\SYSTEM\CurrentControlSet\Control\GraphicsDrivers', ['HwSchMode']),
             ('v', r'HKCU\Software\Microsoft\DirectX\UserGpuPreferences', ['DirectXUserGlobalSettings']),
             ('v', r'HKLM\SOFTWARE\Microsoft\Windows\Dwm', ['OverlayTestMode']), guard=keep_hags), restart='reboot'),
    Item('mmcss', 'jogos', 'Prioridade multimídia (MMCSS)',
         'Quanto da CPU fica reservado para tarefas em segundo plano, limite de rede durante mídia e prioridade da '
         'tarefa "Games".',
         Reg(('v', MMCSS, ['SystemResponsiveness', 'NetworkThrottlingIndex', 'NoLazyMode', 'AlwaysOn']),
             ('v', MMCSS + r'\Tasks\Games', ['GPU Priority', 'Priority', 'Scheduling Category', 'SFIO Priority',
                                             'Affinity', 'Background Only', 'Clock Rate']), adapt=adapt_affinity),
         restart='reboot'),
    Item('mmcss-tarefas', 'jogos', 'Prioridade multimídia das outras tarefas',
         'Prioridade e núcleos das outras tarefas do MMCSS: áudio, captura, reprodução, gerenciador de janelas e '
         'pós-processamento da tela.',
         Reg(('k', MMCSS + r'\Tasks', 1, ['GPU Priority', 'Priority', 'Scheduling Category', 'SFIO Priority',
                                          'Affinity', 'Background Only', 'Clock Rate', 'BackgroundPriority']),
             exclude=[MMCSS + r'\Tasks\Games'], adapt=adapt_affinity), restart='reboot'),
    Item('cpu', 'jogos', 'Processador e timer',
         'Prioridade para o programa em primeiro plano, limitação de energia (Power Throttling) e resolução '
         'do timer.',
         Reg(('v', r'HKLM\SYSTEM\CurrentControlSet\Control\PriorityControl', ['Win32PrioritySeparation']),
             ('v', r'HKLM\SYSTEM\CurrentControlSet\Control\Power\PowerThrottling', ['PowerThrottlingOff']),
             ('v', r'HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\kernel',
              ['GlobalTimerResolutionRequests', 'DistributeTimers'])), restart='reboot'),
    Item('kernel', 'jogos', 'Kernel: DPC, threads e latência',
         'Ajustes internos de como o processador atende drivers e o sistema: "cão de guarda" de travamento de '
         'drivers (DPC), threads do sistema, núcleos acordados, timers e latência de energia.',
         Reg(('k', KERNEL, 0, None),
             ('k', EXECUTIVE, 0, None),
             ('v', POWER_KEY, ['Class1InitialUnparkCount', 'EnergyEstimationEnabled', 'EventProcessorEnabled',
                               'PerfCalculateActualUtilization', 'MfBufferingThreshold', 'TimerRebaseThresholdOnDripsExit',
                               'CoalescingTimerInterval', 'ExitLatency', 'ExitLatencyCheckEnabled', 'Latency',
                               'LatencyToleranceDefault', 'LatencyToleranceFSVP', 'LatencyTolerancePerfOverride',
                               'LatencyToleranceScreenOffIR', 'LatencyToleranceVSyncEnabled',
                               'RtlCapabilityCheckLatency']),
             ('v', SESSION, ['CoalescingTimerInterval']),
             ('v', SESSION + r'\Power', ['CoalescingTimerInterval']),
             ('k', r'HKLM\SYSTEM\CurrentControlSet\Control\GraphicsDrivers\Scheduler', 0, None),
             # Os do kernel que já estão em outras opções, os de segurança e os que o próprio Windows mantém.
             exclude=[f'{KERNEL}\\{n}' for n in ('GlobalTimerResolutionRequests', 'DistributeTimers', 'MitigationOptions',
                                                 'MitigationAuditOptions', 'KernelSEHOPEnabled',
                                                 'DisableExceptionChainValidation', 'ObCaseInsensitive',
                                                 'ObUnsecureGlobalNames', 'SeTokenSingletonAttributesConfig')]
                     + [EXECUTIVE + r'\UuidSequenceNumber'],
             adapt=adapt_kernel),
         restart='reboot'),
    Item('interrupcoes', 'jogos', 'Prioridade das interrupções dos dispositivos',
         'Prioridade e núcleos que atendem as interrupções de cada dispositivo PCI (placa de vídeo, NVMe, SATA, '
         'USB, rede, som). Vale para os dispositivos do mesmo modelo; núcleos que o PC não tem são ignorados. '
         'O modo MSI fica com o MSI Utility.',
         # O modo MSI saiu do painel: quem cuida dele é o MSI Utility. Os valores de MSI que ainda estejam num perfil
         # são ignorados (não batem com nenhuma fonte abaixo).
         Devices(('PCI', IRQ + r'\Affinity Policy', ['DevicePolicy', 'DevicePriority', 'AssignmentSetOverride'], IRQ)),
         restart='reboot'),

    # ---------------------------------------------------------- sistema
    Item('memoria', 'sistema', 'Memória e arquivo de paginação',
         'Kernel na RAM, cache do sistema, tamanho do arquivo de paginação e Prefetch.',
         Reg(('v', MM, ['DisablePagingExecutive', 'LargeSystemCache', 'PagingFiles', 'ClearPageFileAtShutdown']),
             ('v', MM + r'\PrefetchParameters', ['EnablePrefetcher', 'EnableSuperfetch'])), restart='reboot'),
    Item('ntfs', 'sistema', 'Sistema de arquivos (NTFS)',
         'Data de último acesso, nomes curtos 8.3, caminhos longos e memória do NTFS.',
         Reg(('v', r'HKLM\SYSTEM\CurrentControlSet\Control\FileSystem',
              ['NtfsDisableLastAccessUpdate', 'NtfsDisable8dot3NameCreation', 'LongPathsEnabled', 'NtfsMemoryUsage'])),
         restart='reboot'),
    Item('tempos', 'sistema', 'Tempos de espera e desligamento',
         'Quanto o Windows espera um programa travado fechar ao desligar, atraso dos apps de inicialização e '
         'separação do svchost.',
         Reg(('v', r'HKLM\SYSTEM\CurrentControlSet\Control', ['WaitToKillServiceTimeout', 'SvcHostSplitThresholdInKB']),
             ('v', DESK, ['HungAppTimeout', 'WaitToKillAppTimeOut', 'AutoEndTasks', 'LowLevelHooksTimeout',
                          'ForegroundLockTimeout']),
             ('v', rf'HKCU\{CV}\Explorer\Serialize', ['StartupDelayInMSec']),
             ('v', rf'HKLM\{CV}\Explorer\Advanced\DelayedApps', ['Delay_Sec'])), restart='reboot'),
    Item('disco-energia', 'sistema', 'Economia de energia do disco',
         'Repouso dos SSDs e HDs e economia de energia da controladora SATA/NVMe (D3 frio e gerenciamento de energia '
         'em tempo real). Vale para os dispositivos do mesmo modelo.',
         Devices(*[(bus, r'Device Parameters\StorPort', STORPORT_POWER, 'Device Parameters') for bus in ('PCI', 'SCSI')]),
         restart='reboot'),
    Item('fastboot', 'sistema', 'Inicialização rápida',
         'A "inicialização rápida" faz o desligar virar uma hibernação parcial.',
         Reg(('v', r'HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Power', ['HiberbootEnabled'])),
         restart='reboot'),
    Item('erros', 'sistema', 'Tela azul e relatório de erros',
         'Tipo de despejo de memória, reinício automático após tela azul e Relatório de Erros do Windows.',
         Reg(('v', r'HKLM\SYSTEM\CurrentControlSet\Control\CrashControl',
              ['CrashDumpEnabled', 'AutoReboot', 'DisplayParameters']),
             ('v', r'HKLM\SOFTWARE\Microsoft\Windows\Windows Error Reporting', ['Disabled', 'DontShowUI', 'LoggingDisabled',
                                                                               'DontSendAdditionalData', 'Consent']),
             ('v', r'HKCU\Software\Microsoft\Windows\Windows Error Reporting', ['Disabled', 'DontShowUI', 'LoggingDisabled',
                                                                               'DontSendAdditionalData', 'Consent']),
             ('v', r'HKLM\SYSTEM\CurrentControlSet\Control\Diagnostics\Performance', ['DisableDiagnosticTracing'])),
         restart='reboot'),
    Item('update', 'sistema', 'Windows Update e Store',
         'Políticas do Windows Update (avisar antes de baixar, sem drivers), horário ativo, Otimização de Entrega, '
         'ferramenta MRT e atualização automática dos apps da Store.',
         Reg(('k', POL + r'\Windows\WindowsUpdate', None, None),
             ('k', POL + r'\Windows\DeliveryOptimization', None, None),
             ('k', POL + r'\Windows\DriverSearching', None, None),
             ('k', POL + r'\MRT', None, None),
             ('k', POL + r'\WindowsStore', None, None),
             ('v', r'HKLM\SOFTWARE\Microsoft\WindowsUpdate\UX\Settings', ['ActiveHoursStart', 'ActiveHoursEnd']),
             ('v', r'HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\DeliveryOptimization\Config', ['DODownloadMode']),
             ('v', rf'HKLM\{CV}\DriverSearching', ['SearchOrderConfig']),
             ('v', rf'HKLM\{CV}\Device Metadata', ['PreventDeviceMetadataFromNetwork']),
             ('v', r'HKLM\SYSTEM\Maps', ['AutoUpdateEnabled']),
             ('v', r'HKLM\SOFTWARE\Microsoft\PolicyManager\current\device\System', ['AllowExperimentation']),
             ('v', r'HKLM\SOFTWARE\Microsoft\PolicyManager\current\device\WiFi',
              ['AllowAutoConnectToWiFiSenseHotspots'])),
         restart='reboot'),
    Item('regional', 'sistema', 'Formatos regionais',
         'Formato de data, hora, número e moeda, primeiro dia da semana e unidade de medida.',
         Reg(('k', r'HKCU\Control Panel\International', 0, None)), restart='logoff'),
    Item('fuso', 'sistema', 'Fuso horário', 'Fuso horário do relógio.', TimeZone()),

    # ---------------------------------------------------------- segurança
    Item('uac', 'seguranca', 'Controle de Conta de Usuário (UAC)',
         'Se o Windows pergunta antes de um programa rodar como administrador, e se escurece a tela ao perguntar. '
         'Sem essa pergunta, vírus e programas maliciosos também viram administrador sem você perceber.',
         Reg(('v', HKLM_POL + r'\System', ['ConsentPromptBehaviorAdmin', 'ConsentPromptBehaviorUser',
                                           'PromptOnSecureDesktop', 'EnableLUA'])),
         restart='reboot'),
    Item('mitigacoes', 'seguranca', 'Proteções Spectre/Meltdown e isolamento de núcleo',
         'Mitigações de falhas do processador e integridade de memória (VBS/HVCI). Desligar dá um pouco de '
         'desempenho, principalmente em processadores antigos, mas deixa o PC exposto a ataques por sites e programas.',
         Reg(('v', MM, ['FeatureSettingsOverride', 'FeatureSettingsOverrideMask']),
             ('v', r'HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\kernel', ['MitigationOptions']),
             ('v', r'HKLM\SYSTEM\CurrentControlSet\Control\DeviceGuard', ['EnableVirtualizationBasedSecurity']),
             ('v', r'HKLM\SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\HypervisorEnforcedCodeIntegrity',
              ['Enabled']), guard=keep_vbs),
         restart='reboot'),
    Item('remoto', 'seguranca', 'Acesso remoto',
         'Assistência Remota e Área de Trabalho Remota (conexões de entrada).',
         Reg(('v', r'HKLM\SYSTEM\CurrentControlSet\Control\Remote Assistance', ['fAllowToGetHelp']),
             ('v', r'HKLM\SYSTEM\CurrentControlSet\Control\Terminal Server', ['fDenyTSConnections']))),
    Item('avisos', 'seguranca', 'SmartScreen e avisos de segurança',
         'SmartScreen para apps e arquivos baixados, aviso "Abrir arquivo – Aviso de segurança" ao abrir .exe, .bat '
         'e outros, e notificações da Segurança do Windows. Desligar isso deixa o PC menos protegido.',
         Reg(('v', rf'HKLM\{CV}\Explorer', ['SmartScreenEnabled']),
             ('k', rf'HKCU\{CV}\Policies\Associations', 0, None),
             ('v', r'HKLM\SOFTWARE\Microsoft\Windows Defender Security Center\Notifications',
              ['DisableNotifications', 'DisableEnhancedNotifications'])), restart='logoff'),

    # ---------------------------------------------------------- energia
    Item('energia', 'energia', 'Planos de energia e hibernação',
         'Importa os planos de energia do perfil com todas as configurações, ativa o mesmo plano e liga ou '
         'desliga a hibernação.',
         Power()),
    Item('energia-opcoes', 'energia', 'Opções de energia visíveis',
         'Opções escondidas do processador que aparecem em "Opções de energia > Alterar configurações avançadas" '
         '(preferência de desempenho, modo de boost, estacionamento de núcleos…). Só mostra ou esconde; os valores '
         'ficam no plano de energia.',
         Reg(('k', POWER_KEY + r'\PowerSettings', 2, ['Attributes']))),

    # ---------------------------------------------------------- serviços e tarefas
    Item('servicos', 'servicos', 'Serviços do Windows',
         'Tipo de inicialização de cada serviço (Automático, Manual, Desativado). Serviços que não existem neste PC '
         'são ignorados.',
         Services(), restart='reboot'),
    Item('drivers-sistema', 'servicos', 'Drivers do sistema',
         'Drivers do Windows que não fazem falta para jogar: moderador de atividade em segundo plano (bam/dam), monitor '
         'de uso de dados da rede (Ndu), bipe do sistema (Beep), proteção do app padrão (UCPD) e estimativa de energia '
         'da GPU (GpuEnergyDrv). Nenhum outro driver é mexido.',
         Drivers(), restart='reboot'),
    Item('tarefas', 'servicos', 'Tarefas agendadas desligadas',
         'Tarefas agendadas que estão desligadas no perfil (telemetria, diagnósticos, atualizadores…).',
         Tasks()),

    # ---------------------------------------------------------- rede
    Item('dns', 'rede', 'Servidores DNS',
         'DNS das placas de rede físicas (ex.: 1.1.1.1 da Cloudflare). A internet pode piscar por um segundo.',
         Dns()),
    Item('tcp', 'rede', 'Parâmetros de TCP',
         'Ajustes de TCP/IP do registro (offload, ACK, TTL, portas).',
         Reg(('v', r'HKLM\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters',
              ['DisableTaskOffload', 'TcpAckFrequency', 'TCPNoDelay', 'DefaultTTL', 'Tcp1323Opts', 'MaxUserPort',
               'TcpTimedWaitDelay'])), restart='reboot'),
    Item('placa-rede', 'rede', 'Placa de rede: opções avançadas e energia',
         'Abas "Avançado" e "Gerenciamento de energia" da placa de rede no Gerenciador de Dispositivos: moderação de '
         'interrupção, Ethernet com economia de energia, controle de fluxo, buffers, offloads e "O computador pode '
         'desligar este dispositivo". Endereço MAC, VLAN, velocidade e jumbo frames nunca são copiados.',
         NetCards(), restart='reboot'),

    # ---------------------------------------------------------- boot e recursos
    Item('bcd', 'avancado', 'Opções de boot (bcdedit)',
         'Timer (dynamic tick, platform clock), hipervisor, DEP e menu de boot.',
         Bcd(), restart='reboot'),
    Item('recursos', 'avancado', 'Recursos opcionais do Windows',
         'Recursos de "Ativar ou desativar recursos do Windows" (.NET 3.5, Hyper-V, impressão em PDF, '
         'SMB 1.0, Media Player…). Ligar um recurso pode precisar de internet.',
         Features(), restart='reboot', slow=True),
]


# ------------------------------------------------- plano Sam - Power (vem com o painel, não depende de perfil)
PLAN_GUID, PLAN_NAME = 'd6e0dce8-3c2c-42ce-8039-eefee084ea4b', 'Sam - Power'
PLAN_FILE = 'plano-sam.pow'
PLAN_ID = 'plano-sam'


def builtin_plan():
    """Dados do plano Sam - Power no formato do item de energia, a partir do .pow que vai junto com o painel."""
    try:
        with open(os.path.join(getattr(sys, '_MEIPASS', APP_DIR), PLAN_FILE), 'rb') as f:
            pow_data = base64.b64encode(f.read()).decode()
    except OSError:
        return None
    return {'plans': [{'guid': PLAN_GUID, 'name': PLAN_NAME, 'builtin': False, 'pow': pow_data}],
            'active': PLAN_GUID, 'active_name': PLAN_NAME}


_plan = Item(PLAN_ID, 'energia', f'Plano de energia {PLAN_NAME}',
             'Plano de energia de alto desempenho que vem com o painel. Funciona sozinho, sem precisar de perfil.',
             Power())
_plan.builtin = builtin_plan()
if _plan.builtin:
    ITEMS.insert(next(i for i, it in enumerate(ITEMS) if it.id == 'energia') + 1, _plan)

# O que cada item faz ao ligar, em português claro (é o que o perfil SamPowerPlan faz; os valores exatos ficam em
# "Ver valores").
ON_TEXT = {
    'tema': ['Modo escuro no Windows e nos apps', 'Transparência desligada',
             'Cor de destaque azul, sem cor na barra de tarefas e nas bordas das janelas'],
    'efeitos': ['Efeitos visuais personalizados: sem animação de janelas, mas com fonte suave, sombra nos ícones e '
                'o conteúdo da janela ao arrastar', 'Sem animação ao minimizar e maximizar',
                'Menus abrem na hora (atraso de 1 ms; o padrão é 400 ms)'],
    'icones': ['Só a Lixeira aparece na área de trabalho'],
    'barra': ['Busca vira só um ícone (sem a caixa de texto)',
              'Esconde Visão de Tarefas, Cortana, Copilot, Pessoas e Windows Ink',
              'Esconde Notícias e Interesses',
              'Em vários monitores, cada barra mostra só os apps daquela tela'],
    'iniciar': ['Não mostra apps mais usados nem documentos recentes', 'Sem aviso de "novo app instalado"',
                'Sem dicas do Windows no Iniciar'],
    'busca': ['Busca sem resultados da web (Bing) e sem Cortana', 'Sem histórico de busca',
              'Não busca na nuvem (conta Microsoft / escola)'],
    'notificacoes': ['Notificações desligadas: sem pop-ups e sem som', 'Nenhuma notificação na tela de bloqueio',
                     'O Windows não abaixa o som do jogo durante chamadas'],
    'explorer': ['Explorador abre em "Este Computador"', 'Mostra as extensões dos arquivos (.exe, .txt…)', 'Arquivos ocultos continuam escondidos',
                 'Acesso rápido sem arquivos recentes', 'Apagar não pede confirmação',
                 'Atalhos novos sem "- Atalho" no nome', 'Cópia de arquivos já abre com os detalhes',
                 'Win+X mostra o Prompt de Comando', 'Sacudir uma janela não minimiza as outras'],
    'mouse': ['Sem aceleração ("Aumentar precisão do ponteiro" desligado): o ponteiro anda sempre igual à mão',
              'Velocidade do ponteiro 10 (o meio), duplo clique e rolagem de 3 linhas como no padrão'],
    'teclado': ['Repetição de teclas com atraso curto e velocidade máxima', 'Num Lock desligado ao ligar o PC',
                'Print Screen tira print normal (não abre o Recorte)',
                'Alt+Shift não troca mais o idioma do teclado no meio do jogo'],
    'acessibilidade': ['Apertar Shift 5 vezes não abre mais as Teclas de Aderência',
                       'Atalhos das Teclas de Alternância e de Filtragem desligados'],
    'buffer': ['Fila de dados do mouse e do teclado cai de 100 para 20 (resposta um pouco mais rápida)'],
    'pol-maquina': ['Telemetria no mínimo e sem programa de melhoria da Microsoft',
                    'Desliga Cortana, Copilot, Notícias e Interesses, OneDrive e busca na web',
                    'Desliga Game DVR, localização, histórico de atividades e sincronização de configurações',
                    'Sem relatório de erros e sem apps/sugestões instalados pela Microsoft'],
    'pol-usuario': ['Sem Windows Spotlight (imagens e dicas)', 'Central de Ações desligada',
                    'Sem sugestões na caixa de busca e sem barra Pessoas', 'Não deixa fixar a Loja na barra'],
    'pol-sistema': ['Esconde páginas das Configurações (Insider, Backup, Solução de problemas, Otimização de '
                    'Entrega…)', 'Sem "Reunir agora" e sem reprodução automática de pendrive/CD',
                    'Mostra o que o Windows está fazendo ao ligar/desligar, sem animação do primeiro logon'],
    'sugestoes': ['Sem apps instalados sozinhos e sem sugestões no Iniciar',
                  'Sem dicas, Spotlight e anúncios na tela de bloqueio', 'ID de anúncio desligado',
                  'O Windows não pede feedback'],
    'digitacao': ['Personalização de digitação e escrita à mão desligada', 'Não coleta seus contatos',
                  'Teclado virtual sem correção automática e sem sugestões'],
    'segundo-plano': ['Apps da Store não rodam em segundo plano', 'Compartilhamento com dispositivos próximos desligado'],
    'permissoes': ['Bloqueia para os apps: localização, contatos, calendário, email, chamadas, documentos, fotos, '
                   'vídeos e diagnóstico', 'Continua liberado: câmera, microfone, Bluetooth, USB e Wi-Fi',
                   'Não se comunica com dispositivos não pareados'],
    'gamebar': ['Modo de Jogo ligado', 'Gravação em segundo plano (Game DVR) desligada',
                'Otimização de tela cheia: o Windows decide'],
    'gpu': ['HAGS (agendamento de GPU por hardware) desligado', 'Otimização de VRR em jogos em janela desligada'],
    'mmcss': ['Reserva de CPU para tarefas em segundo plano cai de 20% para 10%',
              'Sem limite de rede enquanto toca mídia', 'Jogos ganham prioridade alta de CPU e de disco',
              'Jogos rodam em todos os núcleos menos o 0, calculado para o processador de cada PC'],
    'mmcss-tarefas': ['Áudio, captura, reprodução e janelas do Windows também deixam o núcleo 0 livre '
                      '(calculado para o processador de cada PC)',
                      'Prioridades no padrão do Windows'],
    'disco-energia': ['Controladora SATA sem repouso e sem D3 frio (só no mesmo modelo de placa-mãe)',
                      'SSDs sem repouso: o disco não "dorme" e não dá travadinha ao acordar'],
    'cpu': ['O programa em primeiro plano ganha mais tempo de CPU (valor 38; o padrão é 2)',
            'Power Throttling desligado: o Windows não freia apps em segundo plano',
            'Pedido de timer mais preciso vale para o sistema todo'],
    'memoria': ['Kernel e drivers ficam sempre na RAM (não vão para o disco)',
                'Arquivo de paginação no C: com tamanho gerenciado pelo Windows', 'Prefetch ligado (padrão)'],
    'ntfs': ['Não grava a "data de último acesso" dos arquivos', 'Não cria nomes curtos 8.3',
             'Aceita caminhos de pasta com mais de 260 caracteres'],
    'tempos': ['Ao desligar o PC, espera só 2 s por um programa travado', 'Apps de inicialização abrem sem atraso',
               'Menos processos svchost (serviços agrupados)'],
    'fastboot': ['Inicialização rápida desligada: desligar desliga de verdade (o boot fica um pouco mais lento)'],
    'erros': ['Relatório de Erros do Windows desligado, sem janelas e sem enviar nada',
              'Em tela azul grava só um despejo pequeno e reinicia sozinho',
              'Sem rastreamento de diagnóstico no boot e no logon'],
    'update': ['Windows Update avisa antes de baixar (não baixa sozinho)', 'Não instala drivers pelo Windows Update',
               'Não oferece a Ferramenta de Remoção (MRT)', 'A Loja não atualiza apps sozinha',
               'Horário ativo das 8h às 17h', 'Ignora as travas de compatibilidade da Microsoft nas atualizações',
               'Mapas e informações de dispositivos não são baixados sozinhos'],
    'regional': ['Formatos do Brasil: data dd/MM/aaaa, hora 24h, R$ e vírgula decimal'],
    'fuso': ['Fuso horário de Brasília'],
    'uac': ['UAC sem aviso: programas viram administrador sem perguntar', 'Sem tela escura ao pedir permissão'],
    'mitigacoes': ['Desliga as proteções Spectre/Meltdown do processador'],
    'remoto': ['Assistência Remota desligada', 'Área de Trabalho Remota continua bloqueada'],
    'energia': ['Importa e ativa o plano de energia do perfil (Sam - Power), com todas as configurações dele',
                'Hibernação desligada (libera espaço no disco)'],
    'servicos': ['Desativa serviços de telemetria, diagnóstico, Temas, Cache de Fontes, sensores, Reprodução '
                 'Automática, fuso horário automático, SSH, atualizador do Edge e extras da AMD e Intel',
                 'Coloca outros em Manual (Windows Update, BITS, Xbox): só iniciam quando precisam'],
    'tarefas': ['Desliga as tarefas agendadas do perfil (atualizadores, Windows Update, licença, diagnóstico de '
                'disco, Autopilot, sincronização offline…)'],
    'dns': ['DNS 1.1.1.1 e 1.0.0.1 (Cloudflare) nas placas de rede'],
    'tcp': ['Tira ajustes antigos de TCP (ACK, TTL, portas) e volta ao padrão do Windows',
            'Offload de tarefas da placa de rede ligado (padrão)'],
    'bcd': ['Desliga o "dynamic tick" e não força HPET/platform tick', 'Sincronização do timer (TSC) "Enhanced"',
            'Menu de boot clássico (F8)'],
    'recursos': ['Liga .NET 3.5, impressão em PDF/XPS, Windows Media Player e PowerShell 2.0',
                 'Desliga Hyper-V, WSL, SMB 1.0, DirectPlay (jogos antigos), Ferramenta de Captura e outros recursos '
                 'que estão desligados no perfil'],
    'drivers-entrada': ['Drivers de mouse e teclado no padrão do Windows (a fila menor fica na opção acima)'],
    'usb-energia': ['Suspensão seletiva desligada nos mouses, teclados e headsets do mesmo modelo que os do perfil',
                    'Hubs e controladores USB não entram em repouso enquanto o PC está ligado'],
    'kernel': ['"Cão de guarda" de DPC desligado: um driver travado congela o PC em vez de dar tela azul',
               'Threads de trabalho extras para o sistema: uma por thread do processador (até 16)',
               'Todos os núcleos acordados desde o boot'],
    'interrupcoes': ['Prioridade alta e núcleos fixos para as interrupções da placa de vídeo, NVMe e SATA '
                     '(só no mesmo modelo de hardware)',
                     'Não mexe no modo MSI (use o MSI Utility)'],
    'placa-rede': ['Economia de energia da placa de rede desligada ("Auto Power Save" e "o computador pode desligar")',
                   'O resto das opções da placa no padrão do driver'],
    'explorer-sistema': ['Menu Energia sem Suspender, Hibernar e Bloquear',
                         'Este Computador mostra só os discos (sem Documentos, Downloads, Imagens…)',
                         'Sem "Compartilhar" no botão direito e sem atalho do Edge na área de trabalho',
                         'Iniciar sem apps mais usados e sem pastas fixadas'],
    'avisos': ['SmartScreen desligado', 'Abrir .exe, .bat, .cmd, .vbs e .reg baixados não mostra aviso',
               'Sem notificações da Segurança do Windows'],
    'drivers-sistema': ['Desativa bam, Ndu, bipe do sistema e UCPD', 'Estimativa de energia da GPU continua ligada'],
    'energia-opcoes': ['Mostra 7 opções escondidas do processador em "Alterar configurações avançadas de energia"'],
}
ON_TEXT[PLAN_ID] = [f'Importa o plano {PLAN_NAME} (se ainda não existir) e deixa ele ativo',
                     'Tem um plano antigo do painel com outro nome? Apague em "Apagar plano de energia" (no fim '
                     'desta página)',
                     'Não mexe na hibernação nem nos outros planos']
for _it in ITEMS:
    _it.on = ON_TEXT.get(_it.id, [])

WIN10_ONLY = {
    'barra': 'No Windows 11 não existem: botão da Cortana, Notícias e Interesses, Pessoas, ícones pequenos e mover '
             'a barra. O resto desta opção funciona.',
}
for _it in ITEMS:
    _it.win10 = WIN10_ONLY.get(_it.id)


# ============================================================== perfil

def os_text():
    v = lambda n: reg_read(r'HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion', n)[0] or ''
    return f'{v("ProductName")} {v("DisplayVersion")} (build {v("CurrentBuild")})'.strip()


def read_items(items, say=lambda s: None):
    """Lê os itens deste PC. Devolve ({id: dados}, [falhas])."""
    out, failed = {}, []

    def one(it):
        try:
            return it, it.kind.capture(), None
        except Exception as e:  # noqa: BLE001 — um item com erro não impede os outros
            return it, None, e
    with ThreadPoolExecutor(max_workers=6) as pool:
        for it, data, err in pool.map(one, items):
            say(f'Lido: {it.title}')
            if err:
                failed.append(f'{it.title}: {err}')
            else:
                out[it.id] = data
    return out, failed


def log_has_changes():
    """O histórico mostra que o painel já aplicou algo neste PC?"""
    try:
        with open(LOG_FILE, encoding='utf-8') as f:
            return '  -- ' in f.read()
    except OSError:
        return False


def other_account():
    """(usuário da sessão, usuário do painel) se o painel foi elevado com outra conta; senão None."""
    me = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"
    try:
        owner = ps("$p = Get-CimInstance Win32_Process -Filter \"Name='explorer.exe'\" | Select-Object -First 1; "
                   "if ($p) { $o = Invoke-CimMethod -InputObject $p -MethodName GetOwner; "
                   "'{0}\\{1}' -f $o.Domain, $o.User }")
    except RuntimeError:
        return None
    if owner and owner.strip('\\') and owner.lower() != me.lower():
        return owner, me
    return None


def ensure_snapshot(say=lambda s: None):
    """Faz a leitura original dos itens que ainda não têm (todos, na primeira vez que o painel abre neste PC).
    O que já foi lido nunca é lido de novo. Devolve (leitura, [falhas])."""
    old = load_snapshot()
    if old is None and (os.path.exists(SNAPSHOT_FILE) or os.path.exists(SNAPSHOT_FILE + '.bak')):
        # Existe, mas não deu para ler: fazer outra agora apagaria a original verdadeira (o PC já pode ter mudado).
        raise RuntimeError(f'o arquivo {SNAPSHOT_FILE} existe, mas não foi possível lê-lo. Ele não foi substituído; '
                           'confira se ele não está bloqueado (OneDrive, antivírus) e abra o painel de novo.')
    snap = old or {'tipo': 'leitura', 'computador': COMPUTER, 'windows': os_text(),
                               'criado': datetime.datetime.now().isoformat(timespec='seconds'), 'items': {}}
    todo = [it for it in ITEMS if it.id not in snap['items']]
    if not snap.get('maquina'):   # leituras antigas não tinham: foram feitas aqui (é o que o painel sempre supôs)
        snap['maquina'] = machine_id()
        if old and not todo:
            save_json(SNAPSHOT_FILE, snap)
    if not todo:
        return snap, []
    items, failed = read_items(todo, say)
    if items:
        if old:   # a reserva vem da leitura que abriu (o arquivo principal pode ser o estragado)
            save_json(SNAPSHOT_FILE + '.bak', old)
        snap['items'].update(items)
        save_json(SNAPSHOT_FILE, snap)
        log(f'Leitura original: {len(items)} itens lidos ({", ".join(sorted(items))})')
    for f in failed:
        log(f'  leitura original falhou: {f}')
    return snap, failed


def capture_profile(say=lambda s: None, path=None, name=None):
    """Lê todos os itens deste PC e grava o perfil. Devolve (caminho, [falhas])."""
    items, failed = read_items(ITEMS, say)
    now = datetime.datetime.now()
    name = name or f'{COMPUTER} {now:%d-%m-%Y %H%M}'
    # Sem o nome da conta do Windows: perfis costumam ser passados para outras pessoas.
    prof = {'tipo': 'perfil', 'versao': 1, 'nome': name, 'computador': COMPUTER, 'windows': os_text(),
            'criado': now.isoformat(timespec='seconds'), 'items': items}
    path = path or unique_profile_path(name)
    save_json(path, prof)
    log(f'Perfil capturado: {path} ({len(items)} itens, {len(failed)} falhas)')
    for f in failed:
        log(f'  falhou: {f}')
    return path, failed


def load_profile(path):
    prof = load_json(path)
    if not isinstance(prof, dict) or not isinstance(prof.get('items'), dict):
        raise ValueError('o arquivo não é um perfil do Painel Sam')
    off = prof.get('off', [])
    if not isinstance(off, list) or not all(isinstance(x, str) for x in off):
        raise ValueError('perfil estragado (lista de opções desligadas inválida)')
    if not isinstance(prof.get('nome', ''), str):
        raise ValueError('perfil estragado (nome inválido)')
    # Opção com dados no formato errado (perfil editado à mão ou de outra versão) fica de fora, em vez de travar
    # o ligar/desligar de todas.
    kinds = {it.id: it.kind for it in ITEMS}
    for k, v in list(prof['items'].items()):
        kind = kinds.get(k)
        if kind is None:
            continue
        if isinstance(kind, (Reg, Devices)):
            ok = isinstance(v, list) and all(isinstance(e, list) and len(e) == 4 and isinstance(e[0], str)
                                             and isinstance(e[1], str) for e in v)
        else:
            ok = isinstance(v, dict)
        if not ok:
            del prof['items'][k]
            log(f'Perfil {os.path.basename(path)}: opção "{k}" ignorada (formato inválido)')
    return prof


# ------------------------------------------------------------- pasta Documentos\PainelSam\Perfis

# Todos os perfis ficam em Documentos\PainelSam\Perfis; é o que aparece na aba Perfis.
PROFILE_DIR = os.path.join(DATA_DIR, 'Perfis')
OLD_PROFILE_DIR = os.path.join(documents_dir(), 'Perfis')  # versões anteriores guardavam aqui
# O perfil que vai junto com o painel (dentro do .exe, ou ao lado do .py). Só este: nenhum outro perfil*.json vai junto.
BUNDLED_PROFILE = 'perfil-SamPowerPlan.json'
BUNDLED_DIR = getattr(sys, '_MEIPASS', APP_DIR)


def is_bundled(path):
    return os.path.basename(path or '').lower() == BUNDLED_PROFILE.lower()


def migrate_old_profiles():
    """Versões anteriores guardavam os perfis em Documentos\\Perfis: move para Documentos\\PainelSam\\Perfis.
    Só move arquivos que são perfis do painel; a pasta antiga só é apagada se ficar vazia."""
    try:
        files = [f for f in os.listdir(OLD_PROFILE_DIR) if f.lower().endswith('.json')]
    except OSError:
        return
    os.makedirs(PROFILE_DIR, exist_ok=True)
    moved = {}
    for f in files:
        src, dst = os.path.join(OLD_PROFILE_DIR, f), os.path.join(PROFILE_DIR, f)
        try:
            load_profile(src)
        except (OSError, ValueError):
            continue  # não é perfil do painel: fica onde está
        if os.path.exists(dst):
            with open(src, 'rb') as a, open(dst, 'rb') as b:
                same = a.read() == b.read()
            if same:
                os.remove(src)  # o mesmo arquivo já está na pasta nova
                moved[os.path.normcase(src)] = dst
                continue
            dst = unique_profile_path(profile_name(load_profile(src), src))  # nome igual, conteúdo diferente
        shutil.move(src, dst)
        moved[os.path.normcase(src)] = dst
        log(f'Perfil movido: {src} -> {dst}')
    last = load_state().get('profile')
    if last and os.path.normcase(last) in moved:
        save_state(profile=moved[os.path.normcase(last)])
    try:
        os.rmdir(OLD_PROFILE_DIR)  # só funciona se ficou vazia
    except OSError:
        pass


def prepare_folders():
    """Cria Documentos\\PainelSam\\Perfis e coloca lá o perfil que vem com o painel (SamPowerPlan), se ainda não
    estiver."""
    migrate_old_profiles()
    os.makedirs(PROFILE_DIR, exist_ok=True)
    src, dst = os.path.join(BUNDLED_DIR, BUNDLED_PROFILE), os.path.join(PROFILE_DIR, BUNDLED_PROFILE)
    if os.path.exists(src):
        try:
            with open(src, 'rb') as a, open(dst, 'rb') as b:
                same = a.read() == b.read()
        except OSError:
            same = False
        if not same:  # não existe ainda, ou o painel trouxe uma versão nova (ele não pode ser editado pela tela)
            shutil.copy2(src, dst)
            log(f'Perfil que vem com o painel copiado para {dst}')


def profile_name(prof, path):
    if prof and prof.get('nome'):
        return prof['nome']
    base = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r'^perfil[-_ ]*', '', base, flags=re.I) or base


def unique_profile_path(name):
    safe = re.sub(r'[\\/:*?"<>|]+', '_', name).strip(' .') or 'perfil'
    path, n = os.path.join(PROFILE_DIR, f'perfil-{safe}.json'), 2
    while os.path.exists(path) or is_bundled(path):   # o nome do perfil que vem com o painel é só dele
        path, n = os.path.join(PROFILE_DIR, f'perfil-{safe} ({n}).json'), n + 1
    return path


def list_profiles():
    """[(caminho, perfil ou None se o arquivo estiver estragado)] da pasta Perfis, os mais novos primeiro."""
    out = []
    try:
        files = [os.path.join(PROFILE_DIR, f) for f in os.listdir(PROFILE_DIR) if f.lower().endswith('.json')]
    except OSError:
        return []
    for p in files:
        try:
            out.append((p, load_profile(p)))
        except (OSError, ValueError):
            out.append((p, None))
    return sorted(out, key=lambda x: str((x[1] or {}).get('salvo') or (x[1] or {}).get('criado') or ''), reverse=True)


def import_profile(src):
    """Copia um perfil de qualquer lugar para Documentos\\PainelSam\\Perfis. Devolve o caminho lá dentro."""
    prof = load_profile(src)
    if prof.get('tipo') in ('backup', 'leitura'):
        raise ValueError('esse arquivo não é um perfil (é um backup ou uma leitura original do painel)')
    if os.path.normcase(os.path.dirname(os.path.abspath(src))) == os.path.normcase(PROFILE_DIR):
        return os.path.abspath(src)
    dst = unique_profile_path(profile_name(prof, src))
    os.makedirs(PROFILE_DIR, exist_ok=True)
    shutil.copy2(src, dst)
    log(f'Perfil importado: {src} -> {dst}')
    return dst


def find_profile():
    """Último perfil usado; senão o que vem com o painel; senão o mais novo da pasta Perfis."""
    last = load_state().get('profile')
    if last and os.path.exists(last):
        try:
            load_profile(last)
            return last
        except (OSError, ValueError):
            pass  # estragado: cai no próximo
    if os.path.exists(os.path.join(PROFILE_DIR, BUNDLED_PROFILE)):
        return os.path.join(PROFILE_DIR, BUNDLED_PROFILE)
    profiles = [p for p, prof in list_profiles() if prof]
    return profiles[0] if profiles else None


def pc_text(prof):
    """" no PC X", ou nada quando o perfil não diz o PC (o perfil que vem com o painel não guarda o nome do PC)."""
    return f' no PC {prof["computador"]}' if prof.get('computador') else ''


def profile_when(prof, key='criado'):
    try:
        return datetime.datetime.fromisoformat(str(prof.get(key) or '')).strftime('%d/%m/%Y %H:%M')
    except (ValueError, AttributeError):
        return '?'


# Windows "lite"/modificados costumam vir sem a Restauração do Sistema: aí não existe ponto de restauração.
HAS_SYSTEM_RESTORE = os.path.exists(os.path.join(SYS32, 'srcore.dll'))


def create_restore_point():
    if not HAS_SYSTEM_RESTORE:
        raise RuntimeError('Este Windows não tem a Restauração do Sistema (foi removida).')
    key = r'HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\SystemRestore'
    old, old_t = reg_read(key, 'SystemRestorePointCreationFrequency')
    reg_write(key, 'SystemRestorePointCreationFrequency', winreg.REG_DWORD, 0)  # tira o limite de 1 por dia
    try:
        ps('Enable-ComputerRestore -Drive ' + psq(SYSDRIVE) + '; Checkpoint-Computer -Description '
           + psq(f'PainelSam {datetime.datetime.now():%Y-%m-%d %H:%M}') + ' -RestorePointType MODIFY_SETTINGS')
    finally:
        reg_write(key, 'SystemRestorePointCreationFrequency', old_t or winreg.REG_DWORD, old)
    log('Ponto de restauração criado.')
    return 'Ponto de restauração criado.'


# ============================================================== interface

FONT = 'Segoe UI'
# Paleta: preto #0B0B0B, vermelho carmesim #8B0D1A e off-white #F5F2ED.
# O vermelho é só para o que está LIGADO (chave) e para a ação principal; o resto é preto, cinza e off-white.
NOIR, CRIMSON, OFFWHITE = '#0B0B0B', '#8B0D1A', '#F5F2ED'
BG, PANEL, SIDEBAR, CARD, BORDER = NOIR, '#111111', '#0E0E0E', '#161616', '#262626'
TEXT, MUTED, DESC, WARN, LINK = OFFWHITE, '#8E8A85', '#CFCAC3', '#BDB7AF', '#CFC5BA'   # sem amarelo no painel
WHITE, GREEN, BLUE, RED = OFFWHITE, OFFWHITE, '#8E8A85', '#E0605F'   # GREEN = "igual ao perfil / ativo"
FAINT, NAVTXT, SELECTED, HOVER = '#8A857F', '#BDB7AF', '#1E1E1E', '#171717'   # FAINT legível (contraste 5:1)
BTN = {'neutral': ('#1F1F1F', '#2A2A2A'), 'primary': (CRIMSON, '#A3121F'),
       'good': (CRIMSON, '#A3121F'), 'danger': ('#1F1F1F', '#2A2A2A')}
# Ordem do menu da esquerda: (título do grupo, [chaves de CATEGORIES])
NAV_GROUPS = [('', ['inicio']),
              ('OTIMIZAÇÕES', [k for k, _, _ in CATEGORIES if any(it.cat == k for it in ITEMS)]),
              ('FERRAMENTAS', ['debloat', 'perfis'])]
CAT_LABEL = {k: label for k, label, _ in CATEGORIES}
# Win32, para rolar sem rastro (ver App._frozen)
WM_SETREDRAW = 0x000B
RDW_INVALIDATE, RDW_ALLCHILDREN, RDW_UPDATENOW = 0x0001, 0x0080, 0x0100


def bullets(lines, limit=15):
    """Lista com •, no máximo limit linhas (uma caixa de mensagem maior que a tela esconde os botões Sim/Não)."""
    lines = list(lines)
    shown = lines[:limit] + ([f'… e mais {len(lines) - limit}'] if len(lines) > limit else [])
    return '\n'.join('•  ' + x for x in shown)


# Opções que deixam o PC menos protegido: ligar pede confirmação com este aviso.
RISKY = {'uac': 'UAC: programas viram administrador sem perguntar (vírus também)',
         'mitigacoes': 'Spectre/Meltdown: proteções do processador desligadas',
         'avisos': 'SmartScreen: arquivos baixados não são verificados',
         'update': 'Windows Update: ignora as travas de compatibilidade da Microsoft'}


def risk_text(items):
    risky = [RISKY[it.id] for it in items if it.id in RISKY]
    return ('\n\nATENÇÃO — estas opções deixam o PC menos protegido:\n' + bullets(risky)) if risky else ''


class Switch(tk.Canvas):
    """Chave liga/desliga desenhada no canvas."""

    def __init__(self, master, command, scale=1.0):
        self.w, self.h = int(50 * scale), int(26 * scale)
        super().__init__(master, width=self.w, height=self.h, bg=CARD, highlightthickness=0, cursor='hand2')
        self.on, self.enabled, self.command = False, False, command
        self.bind('<Button-1>', self._click)
        self._draw()

    def _draw(self):
        self.delete('all')
        w, h = self.w, self.h
        col = CRIMSON if self.on else '#4A4A4A'
        if not self.enabled:
            col = '#4A1016' if self.on else '#262626'  # bloqueada, mas ainda mostra se está ligada
        self.create_oval(0, 0, h, h, fill=col, outline=col)
        self.create_oval(w - h, 0, w, h, fill=col, outline=col)
        self.create_rectangle(h / 2, 0, w - h / 2, h, fill=col, outline=col)
        pad = h * 0.13
        x = w - h + pad if self.on else pad
        self.create_oval(x, pad, x + h - 2 * pad, h - pad, fill='white' if self.enabled else '#3A3A3A', outline='')

    def set(self, on, enabled=True):
        self.on, self.enabled = on, enabled
        self.config(cursor='hand2' if enabled else 'arrow')
        self._draw()

    def _click(self, _):
        if not self.enabled:
            return
        self.on = not self.on
        self._draw()
        self.command(self.on)


class Tooltip:
    """Explicação que aparece ao parar o mouse em cima de um botão."""

    def __init__(self, widget, text, scale=1.0):
        self.w, self.text, self.scale, self.tip, self.job = widget, text, scale, None, None
        widget.bind('<Enter>', self._schedule, add='+')
        widget.bind('<Leave>', self._hide, add='+')
        widget.bind('<ButtonPress>', self._hide, add='+')

    def _schedule(self, _):
        self._cancel()
        self.job = self.w.after(450, self._show)

    def _cancel(self):
        if self.job:
            self.w.after_cancel(self.job)
            self.job = None

    def _show(self):
        self.job = None
        if self.tip or not self.w.winfo_ismapped():
            return
        self.tip = tw = tk.Toplevel(self.w)
        tw.wm_overrideredirect(True)
        tw.configure(bg=BORDER)
        tk.Label(tw, text=self.text, justify='left', wraplength=int(340 * self.scale), bg='#1F1F1F', fg=TEXT,
                 font=(FONT, 9), padx=10, pady=6).pack(padx=1, pady=1)
        tw.update_idletasks()
        x = min(self.w.winfo_rootx() + 10, tw.winfo_screenwidth() - tw.winfo_width() - 8)
        y = self.w.winfo_rooty() + self.w.winfo_height() + 6
        if y + tw.winfo_height() > tw.winfo_screenheight():
            y = self.w.winfo_rooty() - tw.winfo_height() - 6
        tw.wm_geometry(f'+{x}+{y}')

    def _hide(self, _=None):
        self._cancel()
        if self.tip:
            self.tip.destroy()
            self.tip = None


class App:
    def __init__(self, root):
        self.root = root
        self.scale = root.winfo_fpixels('1i') / 96
        root.title(f'Painel Sam {VERSAO} — Otimização do Windows 10')
        try:  # ícone do S no canto da janela e na barra de tarefas (vale também para as janelas filhas)
            root.iconbitmap(default=os.path.join(getattr(sys, '_MEIPASS', APP_DIR), 'PainelSam.ico'))
        except tk.TclError:
            pass
        root.configure(bg=BG)
        # Cabe na área útil da tela (sem a barra de tarefas); se não couber, abre maximizada (1366x768, escala 150%…).
        w, h = self.px(1240), self.px(840)
        area = (ctypes.c_long * 4)()
        try:
            ok = ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)   # SPI_GETWORKAREA
        except (AttributeError, OSError):
            ok = False
        free_w, free_h = (area[2] - area[0], area[3] - area[1]) if ok else (root.winfo_screenwidth(),
                                                                             root.winfo_screenheight())
        fits = w <= free_w - self.px(16) and h <= free_h - self.px(40)
        w, h = min(w, free_w - self.px(16)), min(h, free_h - self.px(40))
        root.geometry(f'{w}x{h}+{area[0] + (free_w - w) // 2 if ok else 0}+{area[1] + (free_h - h) // 2 if ok else 0}')
        root.minsize(min(self.px(980), w), min(self.px(560), h))
        if not fits:
            root.state('zoomed')
        self.q = queue.Queue()
        self.pool = ThreadPoolExecutor(max_workers=6)
        self.busy = False
        self.restore_asked = False
        self.profile, self.profile_path = None, None
        self.snapshot = load_snapshot()   # leitura original deste PC
        self.result = {}       # id -> ('ok', [Change]) | ('err', texto) | ('none', None)
        self.ui = {}           # id -> widgets do card
        self.wraps = []        # (label, tem coluna da direita)
        self.scrollers = {}    # toplevel -> canvas
        self.pages, self.nav, self.nav_mark = {}, {}, {}
        self.current = None
        self.generation = 0    # comparação em andamento (descarta resultados de um perfil antigo)
        self.bloat_vars, self.bloat_loaded, self.bloat_imgs, self.bloat_gen = {}, False, {}, 0
        self.applied_ids = set()   # opções que o painel ligou (painel-estado.json), lidas a cada comparação
        self.on_heads = []         # títulos "Ao ligar" dos cards (mudam conforme o perfil em uso)
        self._pending, self._animating = {}, set()   # rolagem suave: pixels que faltam andar por área
        self._freezing = set()                         # áreas com o desenho congelado agora (ver _frozen)

        style = ttk.Style()
        style.theme_use('clam')
        style.configure('Dark.Vertical.TScrollbar', troughcolor=BG, background='#262626', bordercolor=BG,
                        arrowcolor=MUTED, lightcolor='#262626', darkcolor='#262626', gripcount=0)
        style.map('Dark.Vertical.TScrollbar', background=[('active', '#3A3A3A')])

        self._build_header()
        self._build_footer()
        self._build_sidebar()
        self._build_content()
        for key, label, intro in CATEGORIES:
            self._build_page(key, label, intro)
        self.show_page('inicio')
        self.update_snapshot_info()
        root.bind_all('<MouseWheel>', self._wheel)
        root.report_callback_exception = self._report_error
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.after(100, self._poll)

    # ------------------------------------------------------------ helpers de UI
    def px(self, v):
        return int(v * self.scale)

    def button(self, parent, text, cmd, kind='neutral', tip=None, big=False):
        base, hover = BTN[kind]
        b = tk.Button(parent, text=text, command=cmd, bg=base, fg='white', activebackground=hover,
                      activeforeground='white', relief='flat', bd=0, padx=26 if big else 14, pady=12 if big else 6,
                      cursor='hand2', font=(FONT, 13 if big else 10, 'bold' if big else 'normal'),
                      # Borda: os botões escuros não somem no fundo; clara quando o botão tem o foco do teclado (Tab).
                      highlightthickness=1, highlightbackground='#3A3A3A' if base == '#1F1F1F' else base,
                      highlightcolor=OFFWHITE)
        b.bind('<Enter>', lambda e: b.config(bg=hover))
        b.bind('<Leave>', lambda e: b.config(bg=base))
        if tip:
            Tooltip(b, tip, self.scale)
        return b

    def label(self, parent, text, size=10, color=TEXT, bold=False, bg=CARD, **kw):
        kw.setdefault('justify', 'left')
        kw.setdefault('anchor', 'w')
        return tk.Label(parent, text=text, font=(FONT, size, 'bold' if bold else 'normal'), fg=color, bg=bg, **kw)

    def wrap(self, lbl, has_right=False):
        self.wraps.append((lbl, has_right))
        return lbl

    def gradient_bar(self, parent, height, colors=(NOIR, CRIMSON, NOIR)):
        """Faixa fina em degradê (preto → carmesim → preto), redesenhada quando muda de largura."""
        c = tk.Canvas(parent, height=height, bg=NOIR, highlightthickness=0, bd=0)

        def mix(a, b, f):
            a, b = [int(a[i:i + 2], 16) for i in (1, 3, 5)], [int(b[i:i + 2], 16) for i in (1, 3, 5)]
            return '#%02x%02x%02x' % tuple(round(x + (y - x) * f) for x, y in zip(a, b))

        def draw(e):
            c.delete('all')
            steps = max(2, e.width // 4)
            for i in range(steps):
                pos = i / (steps - 1) * (len(colors) - 1)
                k = min(int(pos), len(colors) - 2)
                x0, x1 = e.width * i // steps, e.width * (i + 1) // steps + 1
                c.create_rectangle(x0, 0, x1, height, fill=mix(colors[k], colors[k + 1], pos - k), outline='')
        c.bind('<Configure>', draw)
        return c

    def badge(self, parent, text, bg, fg):
        tk.Label(parent, text=text, font=(FONT, 8, 'bold'), bg=bg, fg=fg, padx=7, pady=1).pack(side='left',
                                                                                            padx=(8, 0))

    def card(self, parent, accent=None, pady=(0, 12)):
        outer = tk.Frame(parent, bg=CARD, highlightthickness=2 if accent else 1,
                         highlightbackground=accent or BORDER, highlightcolor=accent or BORDER)
        outer.pack(fill='x', pady=pady)
        body = tk.Frame(outer, bg=CARD, padx=20, pady=16)
        body.pack(fill='x')
        return body

    def info(self, msg):
        messagebox.showinfo('Painel Sam', msg, parent=self.root)

    def confirm(self, msg, warn=False):
        return messagebox.askyesno('Painel Sam', msg, parent=self.root, icon='question')   # sem triângulo amarelo

    def status(self, text):
        self.status_lbl.config(text=text)

    def set_busy(self, on, text=None):
        self.root.config(cursor='watch' if on else '')
        if text:
            self.status(text)
        for it in ITEMS:
            self.paint_item(it)
        self.root.update_idletasks()

    def say(self, text):
        """Mensagem de status vinda de uma thread."""
        self.q.put(('msg', text))

    # ------------------------------------------------------------ montagem
    def _build_header(self):
        h = tk.Frame(self.root, bg=PANEL, padx=22, pady=12)
        h.pack(side='top', fill='x')
        self.gradient_bar(self.root, self.px(3)).pack(side='top', fill='x')
        left = tk.Frame(h, bg=PANEL)
        left.pack(side='left')
        title = tk.Frame(left, bg=PANEL)
        title.pack(anchor='w')
        self.label(title, 'PAINEL SAM', 18, WHITE, True, bg=PANEL).pack(side='left')
        admin, bg, fg = ('ADMINISTRADOR', '#1F1F1F', OFFWHITE) if is_admin() else ('SEM ADMIN — só leitura', '#1F1F1F',
                                                                                    RED)
        tk.Label(title, text=admin, font=(FONT, 8, 'bold'), bg=bg, fg=fg, padx=7, pady=1).pack(side='left', padx=(12, 0))
        self.label(left, 'Otimização do Windows 10 para jogos', 10, MUTED, bg=PANEL).pack(anchor='w')
        if sys.getwindowsversion().build >= 22000:
            self.label(left, 'Windows 11 detectado: o painel e o SamPowerPlan foram feitos para o Windows 10. Algumas '
                             'opções podem não funcionar. Crie um ponto de restauração antes.', 10, RED,
                       bg=PANEL).pack(anchor='w')
        right = tk.Frame(h, bg=PANEL)
        right.pack(side='right')
        self.label(right, 'Perfil em uso', 9, MUTED, bg=PANEL, anchor='e').pack(anchor='e')
        self.chip = self.button(right, 'nenhum  ▾', lambda: self.show_page('perfis'), 'neutral',
                                'Trocar, salvar ou importar perfis.')
        self.chip.pack(anchor='e')

    def _build_footer(self):
        tk.Frame(self.root, bg=BORDER, height=1).pack(side='bottom', fill='x')
        f = tk.Frame(self.root, bg=PANEL, padx=16, pady=8)
        f.pack(side='bottom', fill='x')
        right = tk.Frame(f, bg=PANEL)
        right.pack(side='right')
        for text, cmd, tip in (
                ('Ponto de restauração', self.create_restore,
                 'Cria um ponto de restauração: dá para voltar as configurações do Windows para este momento (se este '
                 'Windows tiver a Restauração do Sistema).'),
                ('Histórico', self.open_log, 'Tudo o que o painel já mudou, com o valor antigo e o novo.'),
                ('Pasta do painel', self.open_folder,
                 'Documentos\\PainelSam: perfis, leitura original e histórico deste PC.')):
            self.button(right, text, cmd, tip=tip).pack(side='left', padx=3)
        left = tk.Frame(f, bg=PANEL)
        left.pack(side='left', fill='x', expand=True)
        self.status_lbl = self.label(left, 'Pronto.', 10, DESC, bg=PANEL)
        self.status_lbl.pack(anchor='w')
        self.pending_row = tk.Frame(left, bg=PANEL)
        self.pending_lbl = self.label(self.pending_row, '', 10, WARN, bg=PANEL)
        self.pending_lbl.pack(side='left')
        self.pending_btn = self.button(self.pending_row, '', None, 'primary')
        self.pending_btn.pack(side='left', padx=(10, 0))

    def _build_sidebar(self):
        side = tk.Frame(self.root, bg=SIDEBAR, width=self.px(240))
        side.pack(side='left', fill='y')
        side.pack_propagate(False)
        tk.Frame(self.root, bg=BORDER, width=1).pack(side='left', fill='y')
        nav = tk.Frame(side, bg=SIDEBAR, padx=10, pady=6)
        nav.pack(fill='x')
        for group, keys in NAV_GROUPS:
            if group:
                self.label(nav, group, 8, FAINT, True, bg=SIDEBAR, padx=12).pack(anchor='w', pady=(6, 1))
            for key in keys:
                f = tk.Frame(nav, bg=SIDEBAR, cursor='hand2')
                f.pack(fill='x', pady=1)
                mark = tk.Frame(f, bg=SIDEBAR, width=3)
                mark.pack(side='left', fill='y')
                name = tk.Label(f, text=CAT_LABEL[key], font=(FONT, 10), fg=NAVTXT, bg=SIDEBAR, anchor='w',
                                padx=12, pady=3, cursor='hand2')
                name.pack(side='left', fill='x', expand=True)
                count = tk.Label(f, text='', font=(FONT, 9), fg=MUTED, bg=SIDEBAR, padx=10, cursor='hand2')
                count.pack(side='right')
                for w in (f, name, count):
                    w.bind('<Button-1>', lambda e, k=key: self.show_page(k))
                    w.bind('<Enter>', lambda e, k=key: self._nav_paint(k, True))
                    w.bind('<Leave>', lambda e, k=key: self._nav_paint(k, False))
                Tooltip(count, 'Opções iguais ao perfil / opções desta seção', self.scale)
                self.nav[key] = (f, name, count)
                self.nav_mark[key] = mark
        bottom = tk.Frame(side, bg=SIDEBAR, padx=22, pady=14)
        bottom.pack(side='bottom', fill='x')
        self.label(bottom, 'LEITURA ORIGINAL', 8, FAINT, True, bg=SIDEBAR).pack(anchor='w')
        self.snap_side = self.label(bottom, '', 9, MUTED, bg=SIDEBAR, wraplength=self.px(200))
        self.snap_side.pack(anchor='w', pady=(2, 0))

        def fit(_=None):
            # Tela baixa (1366x768, escala 150%): o quadro da leitura sai para o menu caber inteiro.
            if side.winfo_height() - nav.winfo_reqheight() >= bottom.winfo_reqheight():
                if not bottom.winfo_ismapped():
                    bottom.pack(side='bottom', fill='x')
            elif bottom.winfo_ismapped():
                bottom.pack_forget()
        side.bind('<Configure>', fit, add='+')

    def _nav_paint(self, key, hover=False):
        self.nav_mark[key].config(bg=CRIMSON if key == self.current else SIDEBAR)
        f, name, count = self.nav[key]
        bg = SELECTED if key == self.current else (HOVER if hover else SIDEBAR)
        for w in (f, name, count):
            w.config(bg=bg)
        name.config(fg='white' if key == self.current else NAVTXT,
                    font=(FONT, 10, 'bold' if key == self.current else 'normal'))

    def _build_content(self):
        wrap = tk.Frame(self.root, bg=BG)
        wrap.pack(side='left', fill='both', expand=True)
        self.canvas, self.inner = self.scroll_area(wrap, BG)
        self.canvas.bind('<Configure>', lambda e: self._rewrap(e.width), add='+')
        self.scrollers[str(self.root)] = self.canvas

    def _rewrap(self, width):
        for lbl, has_right in self.wraps:
            lbl.config(wraplength=max(self.px(260), width - self.px(120) - (self.px(230) if has_right else 0)))

    def _build_page(self, key, label, intro):
        page = tk.Frame(self.inner, bg=BG, padx=28, pady=22)
        self.label(page, label, 20, WHITE, True, bg=BG).pack(anchor='w')
        self.wrap(self.label(page, intro, 10, MUTED, bg=BG)).pack(anchor='w', fill='x', pady=(2, 14))
        if key == 'inicio':
            self._build_home(page)
        elif key == 'perfis':
            self._build_profiles_page(page)
        elif key == 'debloat':
            self._build_debloat_page(page)
        else:
            row = tk.Frame(page, bg=BG)
            row.pack(anchor='w', pady=(0, 14))
            self.button(row, 'Ligar todas desta seção', lambda k=key: self.batch_category(k, True), 'good',
                        'Deixa todas as opções desta seção iguais ao perfil.').pack(side='left')
            self.button(row, 'Desligar todas desta seção', lambda k=key: self.batch_category(k, False),
                        tip='Volta todas as opções desta seção ao valor da leitura original.').pack(side='left', padx=6)
            for it in ITEMS:
                if it.cat == key:
                    self._build_card(page, it)
            if key == 'energia':
                self._build_plan_delete(page)
        self.pages[key] = page

    # ------------------------------------------------------------ apagar plano de energia
    def _build_plan_delete(self, page):
        body = self.card(page, pady=(0, 10))
        self.label(body, 'Apagar plano de energia', 12, WHITE, True).pack(anchor='w')
        self.wrap(self.label(body, 'Apaga deste PC um plano que você não quer mais — por exemplo um plano antigo do '
                                   'painel, para depois ligar a opção acima e importar o novo. Os planos que vêm com o '
                                   'Windows não aparecem aqui. Se o plano estiver ativo, o Equilibrado fica ativo no '
                                   'lugar dele.', 10, MUTED)).pack(anchor='w', fill='x', pady=(2, 10))
        self.plan_rows = tk.Frame(body, bg=CARD)
        self.plan_rows.pack(fill='x')

    def load_plans(self):
        for w in self.plan_rows.winfo_children():
            w.destroy()
        try:
            plans = [p for p in power_plans() if p[0] not in BUILTIN_PLANS]
        except RuntimeError as e:
            self.label(self.plan_rows, f'Não deu para ler os planos: {e}', 10, MUTED).pack(anchor='w')
            return
        if not plans:
            self.label(self.plan_rows, 'Nenhum plano além dos que vêm com o Windows.', 10, MUTED).pack(anchor='w')
            return
        for g, name, active in plans:
            row = tk.Frame(self.plan_rows, bg=CARD)
            row.pack(fill='x', pady=3)
            self.label(row, name + ('   (ativo)' if active else ''), 10, WHITE if active else DESC).pack(side='left')
            self.button(row, 'Apagar', lambda g=g, n=name, a=active: self.delete_plan_ui(g, n, a), 'danger',
                        'Apaga este plano do PC.').pack(side='right')

    def delete_plan_ui(self, guid, name, active):
        if not self.guard():
            return
        extra = '\n\nEle está ativo: o Equilibrado fica ativo no lugar.' if active else ''
        if not self.confirm(f'Apagar o plano de energia "{name}" deste PC?{extra}\n\nNão dá para desfazer (a não '
                            'ser importando o plano de novo).', warn=True):
            return

        def done(switched, e):
            if e:
                messagebox.showerror('Painel Sam', f'Não deu para apagar "{name}":\n{e}', parent=self.root)
            else:
                self.info(f'Plano "{name}" apagado.' + (f'\n\nAtivo agora: {switched}.' if switched else ''))
            self.load_plans()
            self.refresh()
        self.run_task(f'Apagando o plano "{name}"…', lambda: delete_plan(guid), done)

    def _build_home(self, page):
        body = self.card(page, accent='#3A3A3A')
        self.gradient_bar(body.master, self.px(4)).pack(side='top', fill='x', before=body)
        top = tk.Frame(body, bg=CARD)
        top.pack(fill='x')
        self.label(top, 'PERFIL EM USO', 8, MUTED, True).pack(anchor='w')
        name_row = tk.Frame(top, bg=CARD)
        name_row.pack(anchor='w')
        self.hero_name = self.label(name_row, 'Nenhum perfil', 20, WHITE, True)
        self.hero_name.pack(side='left')
        self.hero_rec = tk.Label(name_row, text='★ RECOMENDADO', font=(FONT, 9, 'bold'), bg=CRIMSON, fg=OFFWHITE,
                                 padx=8, pady=2)

        self.hero_info = self.wrap(self.label(top, 'Em Perfis (menu à esquerda), capture as configurações deste PC ou importe o '
                                                   'perfil que alguém te mandou.', 9, MUTED))
        self.hero_info.pack(anchor='w', fill='x')
        self.hero_text = self.label(body, '', 12, WHITE, True)
        self.hero_text.pack(anchor='w', pady=(16, 6))
        self.hero_bar = tk.Canvas(body, height=self.px(10), bg=CARD, highlightthickness=0)
        self.hero_bar.pack(fill='x')
        self.bar_frac = 0.0
        self.hero_bar.bind('<Configure>', lambda e: self.draw_bar())
        btns = tk.Frame(body, bg=CARD)
        btns.pack(anchor='w', pady=(18, 0))
        self.button(btns, 'TRANSFORMAR ESTE WINDOWS', self.transform, 'good', big=True,
                    tip='Liga todas as opções do perfil de uma vez. Você vê o resumo e confirma antes.').pack(side='left')
        self.button(btns, 'Voltar ao original', self.undo_all, 'danger',
                    tip='Desliga tudo: volta cada configuração ao valor da leitura original deste PC. Não reinstala '
                        'apps removidos no Debloat.').pack(side='left', padx=(12, 0))
        self.button(btns, 'Salvar o que fiz como perfil…', self.save_profile_ui, 'neutral',
                    tip='Cria um perfil com as opções que estão ligadas neste PC agora. Não muda nada.').pack(
            side='left', padx=(12, 0))

        if IS_WIN11:
            warn = self.card(page, accent='#E8C27A')
            self.label(warn, 'Este PC é Windows 11', 13, '#E8C27A', True).pack(anchor='w')
            self.wrap(self.label(warn, 'O painel e o perfil SamPowerPlan foram feitos no Windows 10. Quase tudo funciona '
                                       'igual no Windows 11, mas as opções marcadas "PARTE SÓ NO WINDOWS 10" têm partes '
                                       'que não fazem efeito aqui, e a lista do Debloat é a dos apps do Windows 10.',
                                 10, DESC)).pack(anchor='w', fill='x', pady=(4, 0))

        how = self.card(page)
        self.label(how, 'Como funciona', 13, WHITE, True).pack(anchor='w', pady=(0, 8))
        steps = (('1', 'Leitura original',
                  'Na primeira vez que o painel abre num PC, ele anota como cada configuração daquele Windows está. '
                  'Nada é mudado nessa hora.'),
                 ('2', 'Ligar = igual ao perfil',
                  'Cada opção tem uma chave. Ligada, a configuração fica igual ao perfil em uso. O botão vermelho grande '
                  'liga todas de uma vez.'),
                 ('3', 'Desligar = volta ao original',
                  'Desligar volta a configuração para o valor da leitura original daquele PC.'),
                 ('4', 'Reinicie o PC', 'Muitas opções só valem depois de reiniciar.'))
        for num, title, text in steps:
            row = tk.Frame(how, bg=CARD)
            row.pack(fill='x', pady=4)
            tk.Label(row, text=num, font=(FONT, 14, 'bold'), fg=MUTED, bg=CARD, width=2).pack(side='left', anchor='n')
            box = tk.Frame(row, bg=CARD)
            box.pack(side='left', fill='x', expand=True, padx=(8, 0))
            self.label(box, title, 11, WHITE, True).pack(anchor='w')
            self.wrap(self.label(box, text, 10, DESC)).pack(anchor='w', fill='x')

        tools = self.card(page)
        self.label(tools, 'Ferramentas', 13, WHITE, True).pack(anchor='w', pady=(0, 8))
        for title, text, key in (('Debloat', 'Escolha quais apps que vêm com o Windows quer tirar.', 'debloat'),
                                 ('Perfis', 'Troque de perfil, monte o seu e mande para um amigo, ou importe um.',
                                  'perfis')):
            row = tk.Frame(tools, bg=CARD)
            row.pack(fill='x', pady=4)
            box = tk.Frame(row, bg=CARD)
            box.pack(side='left', fill='x', expand=True)
            self.label(box, title, 11, WHITE, True).pack(anchor='w')
            self.label(box, text, 10, DESC).pack(anchor='w')
            self.button(row, 'Abrir', lambda k=key: self.show_page(k)).pack(side='right')

    def draw_bar(self):
        c = self.hero_bar
        c.delete('all')
        w, h = c.winfo_width(), c.winfo_height()
        c.create_rectangle(0, 0, w, h, fill=BORDER, outline='')
        if self.bar_frac > 0:
            c.create_rectangle(0, 0, max(h, int(w * self.bar_frac)), h, fill=CRIMSON, outline='')

    def _build_card(self, parent, it):
        body = self.card(parent, pady=(0, 10))
        body.columnconfigure(0, weight=1)
        head = tk.Frame(body, bg=CARD)
        head.grid(row=0, column=0, sticky='w')
        self.label(head, it.title, 12, WHITE, True).pack(side='left')
        if it.restart:
            self.badge(head, 'PEDE REINICIAR' if it.restart == 'reboot' else 'PEDE SAIR DA CONTA', '#1F1F1F', '#BDB7AF')
        if it.slow:
            self.badge(head, 'DEMORADO', '#1F1F1F', '#BDB7AF')
        if IS_WIN11 and it.win10:
            self.badge(head, 'PARTE SÓ NO WINDOWS 10', '#3A2A10', '#E8C27A')

        right = tk.Frame(body, bg=CARD)
        right.grid(row=0, column=1, sticky='ne', padx=(16, 0))
        status = self.label(right, 'Verificando…', 9, MUTED, anchor='e')
        status.pack(side='left', padx=(0, 10))
        sw = Switch(right, lambda on, it=it: self.toggle(it, on), self.scale)
        sw.pack(side='left')
        Tooltip(sw, 'Ligar = deixa igual ao perfil.\nDesligar = volta ao valor da leitura original deste PC.',
                self.scale)

        left = tk.Frame(body, bg=CARD)
        left.grid(row=1, column=0, columnspan=2, sticky='ew')
        self.wrap(self.label(left, it.desc, 10, MUTED)).pack(anchor='w', fill='x', pady=(2, 0))
        if IS_WIN11 and it.win10:
            self.wrap(self.label(left, it.win10, 10, '#E8C27A')).pack(anchor='w', fill='x', pady=(6, 0))
        if it.on:
            head = self.label(left, 'Ao ligar', 10, GREEN, True)
            head.pack(anchor='w', pady=(10, 0))
            if not it.builtin:   # o texto descreve o SamPowerPlan; outro perfil pode ter valores diferentes
                self.on_heads.append(head)
            # Um texto só para todos os itens (menos peças para o Windows redesenhar ao rolar).
            self.wrap(self.label(left, '\n'.join('•  ' + line for line in it.on), 10, DESC),
                      True).pack(anchor='w', fill='x', padx=(6, 0))
        self.label(left, 'Ao desligar', 10, BLUE, True).pack(anchor='w', pady=(8, 0))
        self.label(left, '•  Volta ao valor da leitura original deste PC.', 10, DESC).pack(anchor='w', padx=(6, 0))
        link = tk.Label(left, text='Ver valores ▸', font=(FONT, 9, 'underline'), fg=LINK, bg=CARD, cursor='hand2')
        link.pack(anchor='w', pady=(8, 0))
        box = tk.Text(left, height=6, font=('Consolas', 9), bg='#0E0E0E', fg='#CFCAC3', relief='flat', padx=10,
                      pady=8, wrap='word', highlightthickness=1, highlightbackground=BORDER)
        link.bind('<Button-1>', lambda e, it=it: self.toggle_details(it))
        self.ui[it.id] = {'status': status, 'switch': sw, 'box': box, 'link': link}

    def show_page(self, key):
        if self.current:
            self.pages[self.current].pack_forget()
        old, self.current = self.current, key
        if old:
            self._nav_paint(old)
        self._nav_paint(key)
        self.pages[key].pack(fill='both', expand=True)
        self._pending.pop(self.canvas, None)
        self.canvas.yview_moveto(0)
        if key == 'debloat' and not self.bloat_loaded:
            self.load_bloat()
        elif key == 'energia':
            self.load_plans()   # a lista muda quando um plano é importado ou apagado

    # ------------------------------------------------------------ rolagem suave
    # As áreas com rolagem andam de 1 em 1 pixel (yscrollincrement=1). A roda do mouse não pula de uma vez:
    # vai deslizando em passos pequenos. Cada passo (e cada arrasto da barra) passa por _frozen, que congela o
    # desenho da área, rola e redesenha tudo de uma vez — sem isso o Windows mostra por um instante o texto na
    # posição velha e na nova (o "rastro").
    def scroll_area(self, parent, bg):
        """Canvas com barra de rolagem e um Frame dentro. Devolve (canvas, frame)."""
        canvas = tk.Canvas(parent, bg=bg, highlightthickness=0, yscrollincrement=1)
        sb = ttk.Scrollbar(parent, orient='vertical', style='Dark.Vertical.TScrollbar',
                           command=lambda *a: self._scrollbar(canvas, *a))
        canvas.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        inner = tk.Frame(canvas, bg=bg)
        win = canvas.create_window((0, 0), window=inner, anchor='nw')
        inner.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(win, width=e.width), add='+')
        return canvas, inner

    def _scrollbar(self, canvas, *args):
        if args[0] == 'scroll' and args[2] == 'units':  # setinhas da barra: um passo de verdade, não 1 pixel
            self.smooth(canvas, int(args[1]) * self.px(48))
        else:
            self._frozen(canvas, lambda: canvas.yview(*args))

    def _frozen(self, canvas, move):
        if canvas in self._freezing:   # chamado de dentro do redesenho (ex.: arrasto da barra): só rola
            move()
            return
        self._freezing.add(canvas)
        hwnd, user32 = canvas.winfo_id(), ctypes.windll.user32
        user32.SendMessageW(hwnd, WM_SETREDRAW, 0, 0)
        try:
            move()
            canvas.update_idletasks()   # o Tk reposiciona o conteúdo, ainda sem aparecer na tela
        finally:
            user32.SendMessageW(hwnd, WM_SETREDRAW, 1, 0)
            user32.RedrawWindow(hwnd, None, None, RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_UPDATENOW)
            try:
                while canvas.tk.dooneevent(_tkinter.WINDOW_EVENTS | _tkinter.DONT_WAIT):
                    pass
                canvas.update_idletasks()   # desenha tudo na posição nova de uma vez
            finally:
                self._freezing.discard(canvas)

    def _wheel(self, e):
        try:
            top = str(e.widget.winfo_toplevel())
        except (AttributeError, KeyError, tk.TclError):
            return
        c = self.scrollers.get(top)
        if c is not None and e.delta:
            self.smooth(c, -e.delta / 120 * self.px(90))

    def smooth(self, canvas, pixels):
        self._pending[canvas] = self._pending.get(canvas, 0) + pixels
        if canvas not in self._animating:
            self._animating.add(canvas)
            self._scroll_step(canvas)

    def _scroll_step(self, canvas):
        left = self._pending.get(canvas, 0)
        try:
            if abs(left) < 1:
                raise tk.TclError
            step = int(left * 0.3) or (1 if left > 0 else -1)
            self._frozen(canvas, lambda: canvas.yview_scroll(step, 'units'))
            self._pending[canvas] = left - step
            canvas.after(8, lambda: self._scroll_step(canvas))
        except tk.TclError:  # chegou ao fim, ou a janela fechou
            self._pending.pop(canvas, None)
            self._animating.discard(canvas)

    # ------------------------------------------------------------ fila de eventos (threads -> UI)
    def _poll(self):
        while True:
            try:
                kind, *args = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                if kind == 'msg':
                    self.status(args[0])
                elif kind == 'call':
                    args[0]()
            except Exception as e:  # noqa: BLE001 — um erro aqui não pode parar a fila
                self._report_error(type(e), e, e.__traceback__)
        self.root.after(80, self._poll)

    def _report_error(self, exc, val, tb):
        """Erros inesperados viram mensagem (com pythonw não existe console)."""
        log(f'  ERRO interno: {val!r}')  # não mexe em busy: pode haver uma operação rodando
        messagebox.showerror('Painel Sam', f'Erro inesperado:\n\n{val}', parent=self.root)

    def run_task(self, text, fn, done):
        self.busy = True
        try:
            self.set_busy(True, text)
        except Exception:
            self.busy = False   # sem isso o painel ficaria travado em "espere a operação atual terminar"
            raise

        def work():
            try:
                r = fn()
                self.q.put(('call', lambda: self._finish(done, r, None)))
            except Exception as e:  # noqa: BLE001 — qualquer falha vira mensagem ao usuário
                self.q.put(('call', lambda err=e: self._finish(done, None, err)))
        threading.Thread(target=work, daemon=True).start()

    def _finish(self, done, result, error):
        self.busy = False
        try:
            self.set_busy(False)
        finally:
            done(result, error)

    def guard(self):
        """True se pode começar uma operação agora (nem operação nem comparação com o perfil em andamento:
        as duas podem usar o DISM, que não aceita duas leituras juntas)."""
        if self.busy:
            self.info('Espere a operação atual terminar.')
            return False
        if len(self.result) < len(ITEMS):
            self.info('Espere a comparação com o perfil terminar (o andamento aparece no rodapé, embaixo à esquerda).')
            return False
        return True

    def close(self):
        if self.busy and not self.confirm('Uma alteração está em andamento. Fechar agora pode deixar uma opção pela '
                                          'metade.\n\nFechar mesmo assim?', warn=True):
            return
        self.root.destroy()
        os._exit(0)   # não espera as leituras que ainda estão rodando em segundo plano

    # ------------------------------------------------------------ início: perfil e leitura original
    def start(self, arg=None):
        """Abre o painel: primeiro a leitura original deste PC (se ainda não foi feita), depois a comparação com o
        perfil (um .json arrastado em cima do .exe entra em Documentos\\PainelSam\\Perfis e já fica em uso).
        Uma coisa de cada vez: as duas leem os recursos do Windows (DISM), que não aceita duas leituras juntas."""
        # Nada aqui pode impedir a leitura original e a comparação lá embaixo (sem elas o painel fica travado).
        try:
            path = import_profile(arg) if arg else find_profile()
        except Exception as e:  # noqa: BLE001
            self.status(f'Não foi possível importar {os.path.basename(arg or "")}: {e}')
            path = find_profile()
        try:
            self.render_profiles()
        except Exception as e:  # noqa: BLE001
            log(f'  ERRO ao listar os perfis: {e!r}')
        if path:
            try:
                self.set_profile(load_profile(path), path, compare=False)
            except Exception as e:  # noqa: BLE001
                self.status(f'Não foi possível abrir o perfil {os.path.basename(path)}: {e}')
        self.update_home()
        first = self.snapshot is None
        touched_before = first and log_has_changes()

        def work():
            snap, failed = ensure_snapshot(self.say)
            return snap, failed, other_account()

        def done(r, e):
            self.refresh()
            if e:
                messagebox.showerror('Painel Sam', f'Não foi possível fazer a leitura original deste PC:\n{e}\n\n'
                                     'Sem ela as chaves ficam bloqueadas (não daria para voltar ao original). Confira '
                                     'se a pasta Documentos aceita gravação (ex.: "Acesso controlado a pastas" do '
                                     'Defender) e abra o painel de novo.', parent=self.root)
                return
            snap, failed, other = r
            self.snapshot = snap
            self.update_snapshot_info()
            if first:
                self.status('Leitura original feita: o painel anotou como este Windows estava.')
            if failed:
                self.info(f'Leitura original incompleta: {len(failed)} ' + ('opções não puderam' if len(failed) > 1
                                                                             else 'opção não pôde')
                          + ' ser lida(s) agora:\n\n' + bullets(f.split(':')[0] for f in failed)
                          + '\n\nO painel tenta ler de novo quando você ligar cada uma. Detalhes no Histórico.')
            for it in ITEMS:
                self.paint_item(it)
            if touched_before:
                self.info('O painel não encontrou a leitura original anterior deste PC, mas o histórico mostra que ele '
                          'já mudou configurações aqui. A leitura nova foi feita agora e pode já incluir essas '
                          'mudanças: "Voltar ao original" vai voltar para como o PC está hoje.')
            if other:
                self.info(f'O painel está rodando com a conta "{other[1]}", mas quem está usando o Windows é '
                          f'"{other[0]}".\n\nAs configurações da conta (tema, mouse, barra de tarefas…) e a pasta '
                          f'Documentos serão as de "{other[1]}". Para mudar a conta "{other[0]}", ela precisa ser '
                          'administradora e abrir o painel ela mesma.')
        self.run_task('Fazendo a leitura original deste Windows (só na primeira vez, nada é alterado)…' if first
                      else 'Conferindo a leitura original…', work, done)

    def update_snapshot_info(self):
        s = self.snapshot
        self.snap_side.config(text=f'Feita em {profile_when(s)}.\nDesligar volta para ela.' if s else
                              'Ainda não feita.')

    def set_profile(self, prof, path, compare=True):
        self.profile, self.profile_path = prof, path
        name = profile_name(prof, path)
        rec = is_bundled(path)
        self.chip.config(text=f'{name}{"  ★" if rec else ""}  ▾')
        self.hero_name.config(text=name)
        if rec:
            self.hero_rec.pack(side='left', padx=(12, 0))
        else:
            self.hero_rec.pack_forget()
        self.hero_info.config(text=('Perfil recomendado: vem com o painel. Nada é aplicado até você clicar.\n'
                                    if rec else '')
                               + (f'Salvo em {profile_when(prof, "salvo")}' if prof.get('salvo') else
                                  f'Capturado em {profile_when(prof)}{pc_text(prof)}  ·  '
                                  f'{prof.get("windows", "")}')
                                   + (f'  ·  baseado em "{prof["baseado_em"]}"' if prof.get('baseado_em') else ''))
        for head in self.on_heads:
            head.config(text='Ao ligar' if rec else 'Ao ligar (como no SamPowerPlan; os valores deste perfil '
                                                     'estão em "Ver valores")')
        save_state(profile=path)
        self.render_profiles()
        if compare:
            self.refresh()

    def sources(self):
        """{id: dados} que cada chave aplica ao ligar: o perfil em uso + as opções próprias do painel (plano Sam - Power)."""
        out = dict((self.profile or {}).get('items', {}))
        out.update({it.id: it.builtin for it in ITEMS if it.builtin})
        return out

    def refresh(self):
        self.generation += 1
        gen, items = self.generation, self.sources()
        self.result = {}
        self.applied_ids = set(applied_data())
        for it in ITEMS:
            self.paint_item(it)

        def one(it):
            if it.id not in items:
                res = ('none', None)
            else:
                try:
                    res = ('ok', it.kind.changes(items[it.id]))
                except Exception as e:  # noqa: BLE001
                    res = ('err', str(e))
            self.q.put(('call', lambda: self.set_result(it, res, gen)))
        for it in ITEMS:
            self.pool.submit(one, it)
        self.status('Comparando este PC com o perfil…')

    def set_result(self, it, res, gen):
        if gen != self.generation:
            return
        self.result[it.id] = res
        self.paint_item(it)
        self.update_home()
        if len(self.result) == len(ITEMS) and not self.busy:
            self.status('Pronto.')

    def off_in_profile(self, it):
        """O perfil em uso não inclui esta opção (o "Transformar" pula ela)."""
        return bool(self.profile) and it.id in self.profile.get('off', [])

    def pending(self, it):
        kind, val = self.result.get(it.id, (None, None))
        return real(val) if kind == 'ok' else []

    def kept(self, it):
        """Diferenças que o painel mantém neste PC para não quebrar algo nele."""
        kind, val = self.result.get(it.id, (None, None))
        return [c for c in val if c.kept] if kind == 'ok' else []

    def leftover(self, it):
        """Opção que o painel ligou e que o perfil em uso (ou a falta de perfil) não cobre."""
        return it.id in self.applied_ids and self.result.get(it.id, ('wait',))[0] == 'none'

    def is_on(self, it):
        return self.result.get(it.id, ('', None))[0] == 'ok' and not self.pending(it)

    def paint_item(self, it):
        ui = self.ui.get(it.id)
        if not ui:
            return
        kind, val = self.result.get(it.id, ('wait', None))
        if self.leftover(it):   # o painel aplicou com outro perfil e este não tem a opção: dá para desligar
            ui['status'].config(text='Ligado antes (não está neste perfil)', fg=GREEN)
            ui['switch'].set(True, is_admin() and not self.busy and self.snapshot is not None)
            if ui['box'].winfo_ismapped():
                self.fill_details(it)
            return
        if not self.profile and not it.builtin:
            text, color = 'Sem perfil', MUTED
        elif kind == 'wait':
            text, color = 'Verificando…', MUTED
        elif kind == 'none':
            text, color = 'Não está neste perfil', MUTED
        elif kind == 'err':
            text, color = 'Erro ao ler', RED
        else:
            val = real(val)
            if not val:
                text, color = 'Igual ao perfil', GREEN
            else:
                text, color = f'{len(val)} diferença' + ('s' if len(val) > 1 else ''), WARN
        if kind == 'ok' and it.builtin:
            text, color = ('Ativo', GREEN) if not val else ('Não está ativo', MUTED)
        if kind == 'ok' and self.kept(it):
            n = len(self.kept(it))
            text += f'  ·  {n} ' + ('ajustes mantidos' if n > 1 else 'ajuste mantido') + ' neste PC'
        if kind == 'ok' and self.off_in_profile(it):
            text += '  ·  desmarcada neste perfil'
        ui['status'].config(text=text, fg=color)
        ok = kind == 'ok'
        ui['switch'].set(ok and not val, ok and is_admin() and not self.busy and self.snapshot is not None)
        if ui['box'].winfo_ismapped():
            self.fill_details(it)

    def update_home(self):
        for key, (f, name, count) in self.nav.items():
            its = [it for it in ITEMS if it.cat == key and self.result.get(it.id, ('',))[0] == 'ok']
            if its:
                on = sum(1 for it in its if self.is_on(it))
                count.config(text=f'{on}/{len(its)}', fg=GREEN if on == len(its) else MUTED)
            elif key != 'debloat':
                count.config(text='')
        if not self.profile:
            self.hero_text.config(text='Nenhum perfil em uso.')
            self.bar_frac = 0
        else:
            its = [it for it in ITEMS if not it.builtin and not self.off_in_profile(it)
                   and self.result.get(it.id, ('',))[0] == 'ok']
            on = sum(1 for it in its if self.is_on(it))
            wait = len(ITEMS) - len(self.result)
            self.bar_frac = on / len(its) if its else 0
            if self.snapshot is None:
                self.hero_text.config(text='Fazendo a leitura original deste PC (só na primeira vez, nada é alterado)…')
            elif wait:
                self.hero_text.config(text=f'Comparando este Windows com o perfil… {len(self.result)} de {len(ITEMS)}')
            elif its and on == len(its):
                self.hero_text.config(text='Este Windows já está igual ao perfil.')
            else:
                self.hero_text.config(text=f'{on} de {len(its)} opções iguais ao perfil')
        self.draw_bar()

    # ------------------------------------------------------------ valores
    def toggle_details(self, it):
        ui = self.ui[it.id]
        if ui['box'].winfo_ismapped():
            ui['box'].pack_forget()
            ui['link'].config(text='Ver valores ▸')
        else:
            self.fill_details(it)
            ui['box'].pack(anchor='w', fill='x', pady=(6, 0))
            ui['link'].config(text='Ocultar valores ▾')

    def fill_details(self, it):
        kind, val = self.result.get(it.id, ('wait', None))
        if kind == 'wait':
            text = 'Ainda comparando…' if self.profile else 'Nenhum perfil em uso.'
        elif kind == 'none':
            text = 'O perfil em uso não tem esta opção.'
        elif kind == 'err':
            text = f'Não foi possível ler esta opção neste PC:\n{val}'
        else:
            ref = 'painel' if it.builtin else 'perfil'
            todo, kept = real(val), [c for c in val if c.kept]
            text = '\n'.join(f'{c.label}\n    agora:  {c.old}\n    {ref}: {c.new}' for c in todo) \
                or 'Tudo igual ao perfil.'
            if kept:
                text += ('\n\nMantido neste PC para não quebrar algo (o painel não muda):\n'
                         + '\n'.join(f'{c.label}\n    agora:  {c.old}\n    motivo: {c.kept}' for c in kept))
        box = self.ui[it.id]['box']
        box.config(state='normal')
        box.delete('1.0', 'end')
        box.insert('1.0', text)
        box.config(height=min(18, text.count('\n') + 1), state='disabled')

    # ------------------------------------------------------------ ligar e desligar
    def ready(self, need_profile=True):
        if not self.guard():
            return False
        if need_profile and not self.profile:
            self.info('Nenhum perfil em uso. Escolha um em Perfis, no menu à esquerda.')
            return False
        if not is_admin():
            self.info('Para mudar o Windows, abra o painel como administrador.')
            return False
        if self.snapshot is None:
            self.info('Espere a leitura original terminar.')
            return False
        if len(self.result) < len(ITEMS):
            self.info('Espere a comparação terminar (o andamento aparece no rodapé, embaixo à esquerda).')
            return False
        return True

    def toggle(self, it, on):
        """Chave do card: ligar deixa igual ao perfil; desligar volta à leitura original."""
        if not self.ready(need_profile=on and not it.builtin):
            self.paint_item(it)
            return
        if on:
            self.turn_on([it], f'Ligando "{it.title}"',
                         ask=f'Ligar "{it.title}"?' + risk_text([it]) if it.id in RISKY else None)
        else:
            self.turn_off([it], f'Desligando "{it.title}"')

    def transform(self):
        if not self.ready():
            return
        win11 = ('Windows 11 detectado: o painel e o SamPowerPlan foram feitos para o Windows 10. Algumas opções '
                 'podem não funcionar ou mudar coisas diferentes.\n\n') if sys.getwindowsversion().build >= 22000 else ''
        self.turn_on([it for it in ITEMS if not it.builtin and not self.off_in_profile(it)],
                     'Transformando este Windows',
                     ask=win11 + 'Deixar este Windows igual ao perfil "{}"?'.format(
                         profile_name(self.profile, self.profile_path)), summary=True)

    def undo_all(self):
        if not self.ready(need_profile=False):   # o que o painel aplicou fica guardado: volta mesmo sem perfil
            return
        self.turn_off(list(ITEMS), 'Voltando ao original', ask=True)

    def batch_category(self, key, on):
        if not self.ready(need_profile=on):
            return
        # Ligando: o plano Sam - Power só pela chave dele, e o que o perfil deixou de fora fica de fora (como no Transformar).
        items = [it for it in ITEMS if it.cat == key and not (on and (it.builtin or self.off_in_profile(it)))]
        if on:
            self.turn_on(items, f'Ligando {CAT_LABEL[key]}', ask=f'Ligar todas as opções de "{CAT_LABEL[key]}"?',
                         summary=True)
        else:
            self.turn_off(items, f'Desligando {CAT_LABEL[key]}', ask=True)

    def turn_on(self, items, title, ask=None, summary=False):
        todo = [(it, self.pending(it)) for it in items if self.pending(it)]
        unread = [it.title for it in items if self.result.get(it.id, ('',))[0] == 'err']
        unread_txt = ('\n\nNão deu para ler neste PC (ficam como estão): ' + ', '.join(unread)) if unread else ''
        if not todo:
            self.info(('Já está tudo igual ao perfil.' if not unread else 'Nada para mudar.') + unread_txt)
            for it in items:
                self.paint_item(it)
            return
        if ask:
            text = ask
            if summary:
                lines = bullets(f'{it.title} ({len(ch)})' for it, ch in todo)
                text += (f'\n\n{sum(len(ch) for _, ch in todo)} alterações em {len(todo)} opções:\n{lines}'
                         + risk_text([it for it, _ in todo])
                         + '\n\nDesligar depois volta cada uma ao valor da leitura original.' + unread_txt)
            if not self.confirm(text, warn=True):
                for it in items:
                    self.paint_item(it)
                return
        self.ask_restore(lambda: self.run_apply(todo, self.sources(), title))

    def turn_off(self, items, title, ask=False):
        snap, applied, cur = self.snapshot['items'], applied_data(), self.sources()
        prof = {it.id: merge_data(applied.get(it.id), cur.get(it.id)) for it in items
                if it.id in applied or it.id in cur}
        missing = [it.title for it in items if it.id in prof and it.id not in snap]

        def work():
            todo, src, unread = [], {}, []
            for it in items:
                if it.id in prof and it.id in snap:
                    try:
                        data = it.kind.revert_data(prof[it.id], snap[it.id])
                        # Voltar ao original desfaz tudo: as proteções de hardware só valem ao ligar (o valor da
                        # leitura original é o que este PC já tinha).
                        ch = [c._replace(kept=None) for c in it.kind.changes(data)]
                    except Exception:  # noqa: BLE001 — uma opção que não dá para ler não impede as outras
                        unread.append(it.title)
                        continue
                    if ch:
                        todo.append((it, ch))
                        src[it.id] = data
                    elif it.id in applied:   # já está como na leitura original: não precisa mais lembrar
                        try:
                            forget_applied(it.id)
                        except OSError:
                            pass
            return todo, src, unread

        def done(r, e):
            if e:
                messagebox.showerror('Painel Sam', f'Falha ao ler a leitura original:\n{e}', parent=self.root)
                return
            todo, src, unread = r
            missing_txt = ('\n\nSem leitura original (não mudam): ' + ', '.join(missing) if missing else '') + (
                '\n\nNão deu para ler neste PC (ficam como estão): ' + ', '.join(unread) if unread else '')
            if not todo:
                self.info(('Nada para voltar.' if unread else 'Já está tudo como na leitura original deste PC.')
                          + missing_txt)
                self.refresh()
                return
            if ask:
                lines = bullets(f'{it.title} ({len(ch)})' for it, ch in todo)
                if not self.confirm(f'Voltar estas opções ao valor da leitura original?\n\n{lines}{missing_txt}'
                                    '\n\nApps removidos no Debloat não voltam (reinstale pela Microsoft Store).',
                                    warn=True):
                    return
            self.run_apply(todo, src, title, turning_on=False)
        self.run_task('Comparando com a leitura original…', work, done)

    def run_apply(self, todo, source, title, turning_on=True):
        """Aplica [(item, [Change])] com os dados de source ({id: dados}). Antes, garante a leitura original:
        uma opção sem leitura original não é alterada (não daria para voltar).
        Ligando, guarda o que foi aplicado; desligando sem erro, esquece (já voltou ao original)."""
        def work():
            snap, _ = ensure_snapshot(self.say)
            errors, restart = [], set()
            log(f'== {title} (perfil: {self.profile_path})')
            for it, ch in todo:
                if it.id not in snap['items']:
                    errors.append(f'{it.title}: sem leitura original deste item — não foi alterado (não daria para '
                                  'voltar).')
                    continue
                self.say(f'{title}: {it.title}…')
                log(f'-- {it.title}')
                try:
                    _, errs = it.kind.apply(source[it.id], {c.key for c in ch}, self.say)
                except Exception as e:  # noqa: BLE001 — um item com erro não impede os outros
                    errs = [str(e)]
                try:
                    if turning_on and len(errs) < len(ch):
                        remember_applied(it.id, source[it.id])
                    elif not turning_on and not errs:
                        forget_applied(it.id)
                except Exception as e:  # noqa: BLE001 — não para as outras opções; só avisa que não ficou anotado
                    errs = errs + [f'aplicado, mas não foi possível anotar em painel-estado.json ({e})']
                for e in errs:
                    log(f'  ERRO {e}')
                if errs:   # para a pessoa: uma linha por opção; os caminhos de registro ficam no Histórico
                    errors.append(f'{it.title}: ' + (errs[0] if len(errs) == 1 and len(errs[0]) < 90 else
                                                     f'{len(errs)} ' + ('ajustes recusados' if len(errs) > 1 else
                                                                        'ajuste recusado') + ' pelo Windows'))
                if it.restart and len(errs) < len(ch):
                    restart.add(it.restart)
            return snap, errors, restart

        def done(r, e):
            if e:
                messagebox.showerror('Painel Sam', f'Falha:\n{e}', parent=self.root)
            else:
                self.snapshot, errors, restart = r
                self.update_snapshot_info()
                if errors:
                    messagebox.showinfo('Painel Sam', 'Algumas alterações não foram feitas (o Windows protege '
                                           'algumas configurações; o resto foi aplicado):\n\n' + bullets(errors)
                                        + '\n\nOs detalhes estão no Histórico (botão no rodapé).', parent=self.root)
                self.status(f'{title}: concluído.')
                self.set_pending(restart)
            self.refresh()
        self.run_task(f'{title}…', work, done)

    def set_pending(self, restart):
        if 'reboot' in restart:
            self.pending_lbl.config(text='Reinicie o PC para tudo valer.')
            self.pending_btn.config(text='Reiniciar agora', command=self.reboot_now)
        elif 'logoff' in restart:
            self.pending_lbl.config(text='Saia da conta e entre de novo para tudo valer.')
            self.pending_btn.config(text='Sair da conta agora', command=self.logoff_now)
        else:
            return
        self.pending_row.pack(anchor='w', pady=(4, 0))

    def ask_restore(self, then):
        if self.restore_asked or not HAS_SYSTEM_RESTORE:
            then()
            return
        answer = messagebox.askyesnocancel(
            'Painel Sam', 'Antes da primeira alteração é recomendado criar um ponto de restauração do Windows '
                          '(leva até 1 minuto).\n\nSim = criar e continuar\nNão = continuar sem criar\n'
                          'Cancelar = não mudar nada agora', parent=self.root, icon='question')
        if answer is None:   # Cancelar: nada muda e a pergunta volta na próxima vez
            for it in ITEMS:
                self.paint_item(it)
            return
        self.restore_asked = True
        if not answer:
            then()
            return

        def done(r, e):
            if e and not self.confirm(f'Não foi possível criar o ponto de restauração:\n{e}\n\nContinuar mesmo assim?',
                                      warn=True):
                self.restore_asked = False   # na próxima alteração pergunta de novo
                return
            then()
        self.run_task('Criando ponto de restauração (pode levar até 1 minuto)…', create_restore_point, done)

    def create_restore(self):
        if not self.guard():
            return
        if not HAS_SYSTEM_RESTORE:
            self.info('Este Windows não tem a Restauração do Sistema (foi removida, comum em Windows modificados). '
                      'Você continua podendo voltar tudo com "Voltar ao original".')
            return
        def done(r, e):
            if not e:   # só deixa de oferecer antes das alterações se o ponto foi criado mesmo
                self.restore_asked = True
            self.info(str(e) if e else r)
        self.run_task('Criando ponto de restauração (pode levar até 1 minuto)…', create_restore_point, done)

    def reboot_now(self):
        if self.confirm('Salve o que estiver aberto.\n\nReiniciar o PC agora? (em 5 segundos)'):
            subprocess.Popen([os.path.join(SYS32, 'shutdown.exe'), '/r', '/t', '5'], creationflags=NO_WINDOW)
            self.status('Reiniciando em 5 segundos…')

    def logoff_now(self):
        if self.confirm('Salve o que estiver aberto.\n\nSair da sua conta do Windows agora?'):
            subprocess.Popen([os.path.join(SYS32, 'shutdown.exe'), '/l'], creationflags=NO_WINDOW)

    # ------------------------------------------------------------ perfis
    def _build_profiles_page(self, page):
        body = self.card(page)
        self.label(body, 'Montar o seu perfil', 13, WHITE, True).pack(anchor='w')
        self.wrap(self.label(body, 'Escolha quais opções entram e salve. Isso NÃO muda nada neste PC: vira um arquivo '
                                   'em Documentos\\PainelSam\\Perfis para você usar depois ou mandar para um amigo, que importa e '
                                   'compara com o PC dele.', 10, DESC)).pack(anchor='w', fill='x', pady=(2, 10))
        row = tk.Frame(body, bg=CARD)
        row.pack(anchor='w')
        for text, cmd, kind, tip in (
                ('Salvar perfil…', self.save_profile_ui, 'primary', 'Escolhe as opções e salva um perfil novo.'),
                ('Importar perfil…', self.import_profile_ui, 'neutral',
                 'Escolhe um perfil (.json) em qualquer lugar e copia para Documentos\\PainelSam\\Perfis.'),
                ('Capturar deste PC', self.capture, 'neutral',
                 'Lê as configurações deste PC e grava como um perfil novo. '
                 'Nada é alterado.'),
                ('Abrir pasta', self.open_profiles_folder, 'neutral', 'Abre Documentos\\PainelSam\\Perfis no Explorador.'),
                ('↻', self.render_profiles, 'neutral', 'Lê a pasta de novo.')):
            self.button(row, text, cmd, kind, tip).pack(side='left', padx=(0, 6))
        self.label(page, 'PERFIS EM DOCUMENTOS\\PAINELSAM\\PERFIS', 8, FAINT, True, bg=BG).pack(anchor='w', pady=(8, 6))
        self.profiles_box = tk.Frame(page, bg=BG)
        self.profiles_box.pack(fill='x')

    def render_profiles(self):
        for w in self.profiles_box.winfo_children():
            w.destroy()
        profiles = list_profiles()
        if not profiles:
            self.label(self.profiles_box, 'Nenhum perfil ainda. Use "Capturar deste PC" ou "Importar perfil…".', 10,
                       MUTED, bg=BG).pack(anchor='w')
            return
        current = os.path.normcase(self.profile_path or '')
        for path, prof in profiles:
            in_use = os.path.normcase(path) == current
            body = self.card(self.profiles_box, accent='#6E6A64' if in_use else None, pady=(0, 8))
            body.columnconfigure(0, weight=1)
            left = tk.Frame(body, bg=CARD)
            left.grid(row=0, column=0, sticky='w')
            head = tk.Frame(left, bg=CARD)
            head.pack(anchor='w')
            self.label(head, profile_name(prof, path), 12, WHITE, True).pack(side='left')
            if in_use:
                self.badge(head, 'EM USO', OFFWHITE, NOIR)
            if is_bundled(path):
                self.badge(head, '★ RECOMENDADO', CRIMSON, OFFWHITE)
                self.badge(head, 'VEM COM O PAINEL', '#1F1F1F', '#BDB7AF')
            if prof:
                known = set(prof['items']) & {it.id for it in ITEMS}   # perfis antigos têm itens que saíram do painel
                n = len(known)
                on = n - len(set(prof.get('off', [])) & known)
                when = (f'salvo em {profile_when(prof, "salvo")}' if prof.get('salvo') else
                        f'capturado em {profile_when(prof)}{pc_text(prof)}')
                info = (f'{on} de {n} opções  ·  {when}'
                        + (f'  ·  baseado em "{prof["baseado_em"]}"' if prof.get('baseado_em') else ''))
            else:
                info = 'Arquivo estragado ou não é um perfil do Painel Sam.'
            self.label(left, info, 9, MUTED if prof else WARN).pack(anchor='w', pady=(2, 0))
            right = tk.Frame(body, bg=CARD)
            right.grid(row=0, column=1, sticky='e')
            if prof and not in_use:
                self.button(right, 'Usar', lambda p=path: self.use_profile(p), 'good').pack(side='left')
            if not in_use and not is_bundled(path):
                self.button(right, 'Apagar', lambda p=path: self.delete_profile(p), 'danger').pack(side='left',
                                                                                              padx=(6, 0))

    def save_profile_ui(self):
        if not self.guard():
            return
        if not self.profile:
            self.info('Escolha primeiro um perfil para servir de base.')
            return
        if len(self.result) < len(ITEMS):   # sem a comparação pronta, as marcações viriam erradas
            self.info('Espere a comparação com o perfil terminar.')
            return
        off = set(self.profile.get('off', []))
        items = []
        for key in NAV_GROUPS[1][1]:
            its = [it for it in ITEMS if it.cat == key and it.id in self.profile['items']]
            if its:
                items.append({'header': CAT_LABEL[key]})
                items += [{'label': it.title, 'sub': ' · '.join(it.on[:2]), 'checked': self.is_on(it), 'id': it.id}
                          for it in its]
        res = self.checklist('Salvar perfil',
                             'Já vêm marcadas as opções que estão LIGADAS neste PC agora (o que você fez). Marque ou '
                             'desmarque o que quiser e continue. Nada muda neste PC.',
                             items, 'Continuar',
                             extra=[('Marcar as do perfil em uso',
                                     lambda vs: [v.set(d['id'] not in off) for d, v in vs])])
        if res is None:
            return
        include = {d['id'] for d, on in res if on}
        if not include:
            self.info('Marque pelo menos uma opção.')
            return
        name = simpledialog.askstring('Painel Sam', 'Nome do perfil:', parent=self.root,
                                      initialvalue=f'{profile_name(self.profile, self.profile_path)} (meu)')
        if not name or not name.strip():
            return
        name = name.strip()
        new = dict(self.profile)
        new.update(nome=name, off=sorted(set(self.profile['items']) - include),
                   baseado_em=profile_name(self.profile, self.profile_path),
                   salvo=datetime.datetime.now().isoformat(timespec='seconds'))
        path = unique_profile_path(name)
        try:
            save_json(path, new)
        except OSError as e:
            messagebox.showerror('Painel Sam', f'Não foi possível salvar:\n{e}', parent=self.root)
            return
        log(f'Perfil salvo: {path} ({len(include)} opções)')
        self.render_profiles()
        if self.confirm(f'Perfil "{name}" salvo em Documentos\\PainelSam\\Perfis com {len(include)} opções.\n\nPara mandar a um '
                        f'amigo, envie o arquivo:\n{os.path.basename(path)}\n\nUsar este perfil agora neste PC?'):
            self.use_profile(path)

    def capture(self):
        if not self.guard():
            return
        name = simpledialog.askstring('Painel Sam', 'Ler as configurações deste PC e gravar como perfil novo em '
                                      'Documentos\\PainelSam\\Perfis? Nada é alterado.\n\nNome do perfil:',
                                      initialvalue=COMPUTER, parent=self.root)
        if not name or not name.strip():
            return

        def done(r, e):
            if e:
                messagebox.showerror('Painel Sam', f'Falha ao capturar:\n{e}', parent=self.root)
                return
            path, failed = r
            text = f'Perfil "{name.strip()}" gravado em Documentos\\PainelSam\\Perfis.'
            if failed:
                text += '\n\nNão foi possível ler:\n' + '\n'.join('• ' + f for f in failed)
            self.info(text)
            self.render_profiles()
        self.run_task('Capturando as configurações deste PC…',
                      lambda: capture_profile(self.say, name=name.strip()), done)

    def import_profile_ui(self):
        if not self.guard():
            return
        src = filedialog.askopenfilename(parent=self.root, title='Importar perfil',
                                         filetypes=[('Perfil do Painel Sam', '*.json'), ('Todos', '*.*')])
        if not src:
            return
        try:
            dst = import_profile(src)
        except (OSError, ValueError) as e:
            messagebox.showerror('Painel Sam', f'Não foi possível importar:\n{e}', parent=self.root)
            return
        self.render_profiles()
        if self.confirm(f'Perfil importado para Documentos\\PainelSam\\Perfis.\n\nUsar "{profile_name(load_profile(dst), dst)}" '
                        'agora? (só compara; nada muda até você ligar as opções)'):
            self.use_profile(dst)

    def use_profile(self, path):
        if not self.guard():
            return
        try:
            self.set_profile(load_profile(path), path)
        except (OSError, ValueError) as e:
            messagebox.showerror('Painel Sam', f'Não foi possível abrir o perfil:\n{e}', parent=self.root)
            return
        self.show_page('inicio')

    def delete_profile(self, path):
        if not self.guard():
            return
        try:
            name = profile_name(load_profile(path), path)
        except Exception:  # noqa: BLE001 — arquivo estragado: mostra o nome do arquivo
            name = os.path.basename(path)
        if not self.confirm(f'Apagar o perfil "{name}"?\n\nO arquivo é apagado de vez (não vai para a Lixeira).'):
            return
        try:
            os.remove(path)
            log(f'Perfil apagado: {path}')
        except OSError as e:
            messagebox.showerror('Painel Sam', f'Não foi possível apagar:\n{e}', parent=self.root)
        self.render_profiles()

    def open_profiles_folder(self):
        os.makedirs(PROFILE_DIR, exist_ok=True)
        os.startfile(PROFILE_DIR)

    # ------------------------------------------------------------ debloat
    def _build_debloat_page(self, page):
        if IS_WIN11:
            self.wrap(self.label(page, 'Este PC é Windows 11: a lista foi feita com os apps do Windows 10. Apps que só '
                                       'vêm no Windows 11 podem não aparecer aqui.', 10,
                                 '#E8C27A', bg=BG)).pack(anchor='w', fill='x', pady=(0, 12))
        row = tk.Frame(page, bg=BG)
        row.pack(anchor='w', pady=(0, 12))
        for text, cmd, kind, tip in (
                ('Marcar recomendados', lambda: self.mark_bloat(True), 'neutral',
                 'Marca só os apps da lista "Recomendado remover".'),
                ('Desmarcar todos', lambda: self.mark_bloat(False), 'neutral', None),
                ('↻ Atualizar lista', lambda: self.guard() and self.load_bloat(), 'neutral',
                 'Lê de novo os apps instalados.'),
                ('Remover selecionados', self.remove_bloat, 'danger', 'Remove os apps marcados. Você confirma antes.')):
            self.button(row, text, cmd, kind, tip).pack(side='left', padx=(0, 6))
        self.bloat_box = tk.Frame(page, bg=BG)
        self.bloat_box.pack(fill='x')

    def load_bloat(self):
        """Lê os apps em segundo plano. O DISM_LOCK cuida de não ler junto com outra operação do DISM;
        se duas leituras se cruzarem, só a mais nova aparece."""
        for w in self.bloat_box.winfo_children():
            w.destroy()
        self.bloat_vars = {}   # as marcações antigas não valem mais (e não podem remover nada)
        self.nav['debloat'][2].config(text='')
        self.bloat_loaded = True
        self.bloat_gen += 1
        gen, size = self.bloat_gen, self.px(22)
        self.label(self.bloat_box, 'Lendo os apps instalados…', 10, MUTED, bg=BG).pack(anchor='w')

        def work():
            try:
                apps, missing = bloat_installed()
                res = apps, missing, bloat_icons(apps, missing, size), None
            except Exception as e:  # noqa: BLE001
                res = None, None, None, e
            self.q.put(('call', lambda: gen == self.bloat_gen and self.render_bloat(*res)))
        self.pool.submit(work)

    def bloat_icon(self, path):
        try:
            img = self.bloat_imgs[path] = self.bloat_imgs.get(path) or tk.PhotoImage(file=path)
        except tk.TclError:  # ícone não gerado: fica só o espaço dele
            img = self.bloat_imgs[''] = self.bloat_imgs.get('') or tk.PhotoImage(width=self.px(22),
                                                                                  height=self.px(22))
        return img

    def render_bloat(self, apps, missing, icons, error):
        for w in self.bloat_box.winfo_children():
            w.destroy()
        self.bloat_vars, self.bloat_imgs = {}, {}
        if error:
            self.label(self.bloat_box, f'Não foi possível ler os apps: {error}', 10, WARN, bg=BG).pack(anchor='w')
            return
        if not apps:
            self.label(self.bloat_box, 'Nenhum app para remover: este Windows já está limpo.', 11, GREEN,
                       bg=BG).pack(anchor='w', pady=(0, 12))
        groups = (('Recomendado remover', 'Quase ninguém usa.', True),
                  ('Pense antes', 'Têm utilidade para algumas pessoas: só tire se não usa.', False))
        for title, hint, rec in groups:
            items = sorted((a for a in apps if a[3] is rec), key=lambda a: a[1].lower())
            gone = sorted((k for k in missing if BLOATWARE[k][2] is rec), key=lambda k: BLOATWARE[k][0].lower())
            if not items and not gone:
                continue
            body = self.card(self.bloat_box)
            head = tk.Frame(body, bg=CARD)
            head.pack(anchor='w')
            self.label(head, title, 12, WHITE, True).pack(side='left')
            count = f'  {len(items)} no PC' + (f' · {len(gone)} já removido(s)' if gone else '')
            self.label(head, count, 10, MUTED).pack(side='left')
            self.label(body, hint, 9, MUTED).pack(anchor='w', pady=(0, 6))
            self.bloat_list(body, items, gone, icons)
        n = sum(1 for _, r in self.bloat_vars.values() if r)
        self.nav['debloat'][2].config(text=str(n) if n else '', fg=WARN)

    def bloat_list(self, parent, items, gone, icons):
        """Lista de apps desenhada num único Canvas: o Canvas pinta tudo de uma vez (fora da tela) e só então
        mostra, então a rolagem não deixa rastro nem corta texto, como acontecia com uma peça por linha."""
        fonts = {k: tkfont.Font(family=FONT, size=s, weight=w) for k, s, w in
                 (('name', 10, 'bold'), ('desc', 9, 'normal'), ('badge', 8, 'bold'))}
        rows = [(pkg, name, desc if pkg == name else f'{desc}   ({pkg})', True) for pkg, name, desc, _ in items]
        rows += [(key, BLOATWARE[key][0], BLOATWARE[key][1], False) for key in gone]
        rh, box, ico = self.px(32), self.px(15), self.px(22)
        c = tk.Canvas(parent, bg=CARD, highlightthickness=0, bd=0, height=rh * len(rows))
        c.pack(anchor='w', fill='x')
        for i, (pkg, name, desc, live) in enumerate(rows):
            y, row = i * rh + rh // 2, f'r{i}'
            x = box + self.px(10)
            if live:
                c.create_rectangle(0, i * rh, 4000, (i + 1) * rh, fill=CARD, outline='', tags=row)
                c.create_rectangle(1, y - box // 2, 1 + box, y + box // 2, outline=MUTED, width=1, tags=(row, row + 'b'))
                c.create_line(4, y, box // 2, y + box // 2 - 4, box - 2, y - box // 2 + 4, fill='white',
                              width=2, state='hidden', tags=(row, row + 'v'))
            c.create_image(x, y, image=self.bloat_icon(icons.get(pkg)), anchor='w', tags=row)
            x += ico + self.px(10)
            c.create_text(x, y, text=name, anchor='w', font=fonts['name'], fill=TEXT if live else FAINT, tags=row)
            x += fonts['name'].measure(name) + self.px(12)
            if not live:
                c.create_text(x, y, text='✓ JÁ REMOVIDO', anchor='w', font=fonts['badge'], fill=MUTED)
                x += fonts['badge'].measure('✓ JÁ REMOVIDO') + self.px(12)
            c.create_text(x, y, text=desc, anchor='w', font=fonts['desc'], fill=MUTED if live else FAINT, tags=row)
            if not live:
                continue
            v = tk.BooleanVar(value=False)

            def paint(*_, v=v, row=row):
                on = v.get()
                c.itemconfigure(row + 'b', fill=CRIMSON if on else '', outline=CRIMSON if on else MUTED)
                c.itemconfigure(row + 'v', state='normal' if on else 'hidden')
            v.trace_add('write', paint)
            c.tag_bind(row, '<Button-1>', lambda e, v=v: v.set(not v.get()))
            c.tag_bind(row, '<Enter>', lambda e: c.config(cursor='hand2'))
            c.tag_bind(row, '<Leave>', lambda e: c.config(cursor=''))
            self.bloat_vars[pkg] = (v, items[i][3])

    def mark_bloat(self, recommended):
        for v, r in self.bloat_vars.values():
            v.set(bool(recommended and r))

    def remove_bloat(self):
        if not self.guard():
            return
        if not is_admin():
            self.info('Para remover apps, abra o painel como administrador.')
            return
        chosen = [p for p, (v, _) in self.bloat_vars.items() if v.get()]
        if not chosen:
            self.info('Marque os apps que quer remover.')
            return
        names = [(bloat_info(p)[1] or (p,))[0] for p in chosen]
        onedrive = '\n\nO OneDrive será fechado na hora.' if ONEDRIVE in chosen else ''
        if not self.confirm(f'Remover {len(chosen)} app(s) de todas as contas deste PC?\n\n{bullets(names)}\n\n'
                            '"Voltar ao original" NÃO reinstala apps. Para ter um de volta, instale pela Microsoft '
                            f'Store.{onedrive}'):
            return

        def done(errors, e):
            if e or errors:
                shown = [str(e)] if e else errors[:15]
                messagebox.showinfo('Painel Sam', 'Alguns apps não foram removidos:\n\n'
                                       + '\n'.join('• ' + x for x in shown), parent=self.root)
            else:
                self.info(f'{len(chosen)} app(s) removido(s).')
            self.load_bloat()
        log(f'== Debloat: {", ".join(chosen)}')
        self.run_task('Removendo apps…', lambda: remove_appx(chosen, self.say), done)

    # ------------------------------------------------------------ diálogos
    def checklist(self, title, hint, items, ok_text='OK', extra=()):
        """Lista com caixas de marcar ({'header': texto} vira um título de grupo).
        Devolve [(item, marcado)] ou None se cancelar."""
        top = tk.Toplevel(self.root, bg=BG)
        top.title(title)
        top.geometry(f'{self.px(720)}x{self.px(600)}')
        top.transient(self.root)
        top.grab_set()
        result = {'value': None}
        frame = tk.Frame(top, bg=BG, padx=16, pady=14)
        frame.pack(fill='both', expand=True)
        self.label(frame, hint, 10, DESC, bg=BG, wraplength=self.px(680)).pack(anchor='w', fill='x', pady=(0, 10))
        bottom = tk.Frame(frame, bg=BG)
        bottom.pack(side='bottom', fill='x', pady=(10, 0))
        box = tk.Frame(frame, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        box.pack(fill='both', expand=True)
        canvas, inner = self.scroll_area(box, CARD)
        inner.config(padx=8, pady=6)
        self.scrollers[str(top)] = canvas

        vars_ = []
        for it in items:
            if 'header' in it:
                self.label(inner, it['header'].upper(), 8, FAINT, True).pack(anchor='w', pady=(12, 0))
                continue
            v = tk.BooleanVar(value=bool(it.get('checked')))
            tk.Checkbutton(inner, text=it['label'], variable=v, bg=CARD, fg=TEXT, selectcolor=BG,
                           activebackground=CARD, activeforeground=TEXT, font=(FONT, 10, 'bold'), anchor='w',
                           justify='left', wraplength=self.px(620), cursor='hand2').pack(anchor='w', fill='x',
                                                                                         pady=(4, 0))
            if it.get('sub'):
                self.label(inner, it['sub'], 8, MUTED, wraplength=self.px(600)).pack(anchor='w', padx=(26, 0))
            vars_.append((it, v))

        def close(ok):
            if ok:
                result['value'] = [(it, v.get()) for it, v in vars_]
            self.scrollers.pop(str(top), None)
            top.destroy()

        self.button(bottom, 'Marcar todos', lambda: [v.set(True) for _, v in vars_]).pack(side='left', padx=(0, 6))
        self.button(bottom, 'Desmarcar todos', lambda: [v.set(False) for _, v in vars_]).pack(side='left', padx=(0, 6))
        for text, fn in extra:
            self.button(bottom, text, lambda fn=fn: fn(vars_)).pack(side='left')
        self.button(bottom, ok_text, lambda: close(True), 'primary').pack(side='right')
        self.button(bottom, 'Cancelar', lambda: close(False)).pack(side='right', padx=6)
        top.protocol('WM_DELETE_WINDOW', lambda: close(False))
        top.wait_window()
        return result['value']

    def open_log(self):
        if os.path.exists(LOG_FILE):
            os.startfile(LOG_FILE)
        else:
            self.info('Ainda não há histórico: nenhuma alteração foi feita.')

    def open_folder(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        os.startfile(DATA_DIR)


# ============================================================== início

def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False


def abs_args():
    """Argumentos com os .json em caminho completo (a versão administrador abre em outra pasta)."""
    return [os.path.abspath(a) if a.lower().endswith('.json') else a for a in sys.argv[1:]]


def relaunch_as_admin():
    if getattr(sys, 'frozen', False):
        exe, params = sys.executable, subprocess.list2cmdline(abs_args())
    else:
        exe = sys.executable
        windowless = os.path.join(os.path.dirname(exe), 'pythonw.exe')
        if os.path.exists(windowless):
            exe = windowless
        params = subprocess.list2cmdline([os.path.abspath(__file__)] + abs_args())
    return ctypes.windll.shell32.ShellExecuteW(None, 'runas', exe, params, APP_DIR, 1) > 32


def selftest():
    """Captura este PC num arquivo temporário e compara com ele mesmo (deve dar quase tudo igual). Não altera nada."""
    if sys.stdout is None:  # .exe sem console
        return
    sys.stdout.reconfigure(encoding='utf-8')
    # O teste nunca escreve em Documentos\PainelSam (leitura original e perfis de verdade ficam lá).
    global DATA_DIR, LOG_DIR, LOG_FILE, STATE_FILE, SNAPSHOT_FILE, PROFILE_DIR, ICON_DIR
    DATA_DIR = tempfile.mkdtemp(prefix='painelsam-teste-')
    LOG_DIR = os.path.join(DATA_DIR, 'Logs')
    LOG_FILE = os.path.join(LOG_DIR, 'painel-sam.log')
    STATE_FILE = os.path.join(DATA_DIR, 'painel-estado.json')
    SNAPSHOT_FILE = os.path.join(DATA_DIR, 'leitura-original.json')
    PROFILE_DIR = os.path.join(DATA_DIR, 'Perfis')
    ICON_DIR = os.path.join(DATA_DIR, 'Icones')
    tmp = os.path.join(DATA_DIR, 'perfil-teste.json')
    path, failed = capture_profile(path=tmp)
    prof = load_profile(path)
    for f in failed:
        print(f'  captura falhou: {f}')
    for it in ITEMS:
        if it.id not in prof['items']:
            continue
        data = prof['items'][it.id]
        size = len(data) if isinstance(data, (list, dict)) else 1
        try:
            ch = real(it.kind.changes(data))
            # A mesma leitura como "leitura original": desligar também não deve mudar nada.
            back = it.kind.changes(it.kind.revert_data(data, data))
            print(f'{it.id:15} {size:4} lidos   {len(ch)} diferenças   {len(back)} ao desligar'
                  + ''.join(f'\n      {c.label}: {c.old} -> {c.new}' for c in (ch + back)[:5]))
        except Exception as e:  # noqa: BLE001
            print(f'{it.id:15} ERRO ao comparar: {e}')
    root = tk.Tk()
    root.withdraw()
    app = App(root)
    # Sem set_profile/start: não grava o perfil temporário como "último usado" nem faz a leitura original.
    app.profile, app.profile_path = prof, path
    app.refresh()
    for key, *_ in CATEGORIES:
        if key != 'debloat':   # a lista de apps usa o DISM junto com a comparação: fica fora do teste
            app.show_page(key)
            root.update()
    print(f'OK: {len(ITEMS)} itens, perfil de {os.path.getsize(path) // 1024} KB, admin={is_admin()}')
    root.destroy()
    shutil.rmtree(DATA_DIR, ignore_errors=True)


def capture_cli():
    """--capture [arquivo.json]: sem arquivo, grava em Documentos\\PainelSam\\Perfis."""
    if sys.stdout is not None:
        sys.stdout.reconfigure(encoding='utf-8')
    i = sys.argv.index('--capture')
    target = sys.argv[i + 1] if i + 1 < len(sys.argv) and sys.argv[i + 1].lower().endswith('.json') else None
    path, failed = capture_profile(lambda s: print(s) if sys.stdout else None,
                                   os.path.abspath(target) if target else None)
    if sys.stdout is not None:
        print(f'Perfil gravado: {path}')
        for f in failed:
            print(f'  não lido: {f}')


def main():
    if '--selftest' in sys.argv:
        selftest()
        return
    if '--capture' in sys.argv:
        capture_cli()
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    if not is_admin():
        if not relaunch_as_admin():
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror('Painel Sam', 'O Painel Sam precisa de permissão de administrador para ler e alterar '
                                               'o Windows.\n\nAbra de novo e clique em "Sim" na pergunta do Windows.')
        return
    try:
        prepare_folders()
    except OSError as e:
        log(f'Não foi possível preparar Documentos\\PainelSam\\Perfis: {e}')
    try:  # a barra de tarefas agrupa como "Painel Sam" (com o ícone dele), não como Python
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('Sam.PainelSam')
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    app = App(root)
    arg = next((os.path.abspath(a) for a in sys.argv[1:] if a.lower().endswith('.json')), None)
    root.after(200, lambda: app.start(arg))
    root.mainloop()


if __name__ == '__main__':
    main()
