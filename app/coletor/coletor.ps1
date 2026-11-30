<#
Coletor Data Worke para relógios de ponto Control iD iDClass.

Roda num computador da empresa, na mesma rede do relógio. A cada 15 minutos (tarefa agendada do
Windows) entra no relógio pela API oficial do iDClass, pede o AFD desde a data que o Data Worke
indicar e manda o arquivo ao Data Worke. Se o gestor ligar a opção, também cadastra no relógio
(nome e CPF) quem está na equipe e falta lá. Nunca apaga nem altera ninguém no relógio.

Uso:
  Instalar coletor Data Worke.bat     instala (pede o endereço, o usuário e a senha do relógio)
  coletor.ps1                         faz uma coleta (é o que a tarefa agendada chama)
  coletor.ps1 -Testar                 faz uma coleta mostrando o resultado na tela
  Desinstalar coletor Data Worke.bat  remove a tarefa e a pasta do programa

O código do coletor e a senha do relógio ficam criptografados pelo Windows (DPAPI) em
C:\ProgramData\DataWorke\Coletor\config.json, pasta que só administradores e o sistema leem.
#>
[CmdletBinding()]
param(
    [switch]$Instalar,
    [switch]$Desinstalar,
    [switch]$Testar,
    [string]$Pasta = '',
    [string]$Config = ''
)

$ErrorActionPreference = 'Stop'
$VERSAO = '1.0'
$TAREFA = 'Data Worke - Coletor do relogio'
$BASE = if ($env:ProgramData) { Join-Path $env:ProgramData 'DataWorke\Coletor' } else { '' }
if (-not $Config -and $BASE) { $Config = Join-Path $BASE 'config.json' }
$PASTA_CFG = if ($Config) { Split-Path -Parent $Config } else { '' }
$LOG = if ($PASTA_CFG) { Join-Path $PASTA_CFG 'coletor.log' } else { '' }
$NO_WINDOWS = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
$PS_NOVO = $PSVersionTable.PSVersion.Major -ge 6

# ------------------------------------------------------------------ utilidades
function Escrever([string]$texto, [switch]$Tela) {
    $linha = '{0:yyyy-MM-dd HH:mm:ss}  {1}' -f (Get-Date), $texto
    if ($LOG) {
        try {
            if ((Test-Path $LOG) -and (Get-Item $LOG).Length -gt 1MB) {
                Move-Item -Force $LOG ($LOG + '.antigo')
            }
            Add-Content -Path $LOG -Value $linha -Encoding UTF8
        } catch { }
    }
    if ($Tela -or $Testar -or $Instalar) { Write-Host $texto }
}

function Proteger([string]$texto) {
    if ($NO_WINDOWS) {
        Add-Type -AssemblyName System.Security
        $b = [Security.Cryptography.ProtectedData]::Protect(
            [Text.Encoding]::UTF8.GetBytes($texto), $null,
            [Security.Cryptography.DataProtectionScope]::LocalMachine)
        return 'dpapi:' + [Convert]::ToBase64String($b)
    }
    return 'texto:' + $texto   # fora do Windows (só nos testes)
}

function Abrir([string]$guardado) {
    if ($guardado -like 'dpapi:*') {
        Add-Type -AssemblyName System.Security
        $b = [Security.Cryptography.ProtectedData]::Unprotect(
            [Convert]::FromBase64String($guardado.Substring(6)), $null,
            [Security.Cryptography.DataProtectionScope]::LocalMachine)
        return [Text.Encoding]::UTF8.GetString($b)
    }
    if ($guardado -like 'texto:*') { return $guardado.Substring(6) }
    return $guardado
}

function Ler-Config {
    if (-not $Config -or -not (Test-Path $Config)) {
        throw 'O coletor não está instalado neste computador (falta o config.json).'
    }
    $c = Get-Content -Raw -Encoding UTF8 $Config | ConvertFrom-Json
    if (-not $c.protocolo) { $c | Add-Member -NotePropertyName protocolo -NotePropertyValue 'https' -Force }
    return $c
}

# O relógio usa um certificado próprio (autoassinado): aceitamos só o dele, no endereço configurado.
$script:HOST_RELOGIO = ''
function Preparar-Rede([string]$relogio) {
    $script:HOST_RELOGIO = ($relogio -split ':')[0]
    if ($PS_NOVO) { return }
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor `
        [Net.SecurityProtocolType]::Tls11 -bor [Net.SecurityProtocolType]::Tls
    if (-not ('DWCertificado' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Net;
using System.Net.Security;
using System.Security.Cryptography.X509Certificates;
public static class DWCertificado {
    public static string Host = "";
    public static bool Validar(object s, X509Certificate c, X509Chain ch, SslPolicyErrors e) {
        if (e == SslPolicyErrors.None) return true;
        HttpWebRequest r = s as HttpWebRequest;
        return r != null && String.Equals(r.RequestUri.Host, Host, StringComparison.OrdinalIgnoreCase);
    }
    public static void Ligar() {
        ServicePointManager.ServerCertificateValidationCallback = new RemoteCertificateValidationCallback(Validar);
    }
}
'@
    }
    [DWCertificado]::Host = $script:HOST_RELOGIO
    [DWCertificado]::Ligar()
}

function Para-Json($obj) {
    # A vírgula impede o PowerShell de desmontar o byte[] num array de objetos.
    return ,([Text.Encoding]::UTF8.GetBytes(($obj | ConvertTo-Json -Depth 8 -Compress)))
}

# ------------------------------------------------------------------ relógio (API do iDClass)
function Relogio($cfg, [string]$comando, $corpo, [string]$sessao = '', [string]$extra = '', [switch]$Bruto) {
    $url = '{0}://{1}/{2}.fcgi' -f $cfg.protocolo, $cfg.relogio, $comando
    $q = @()
    if ($sessao) { $q += 'session=' + [Uri]::EscapeDataString($sessao) }
    if ($extra) { $q += $extra }
    if ($q.Count) { $url += '?' + ($q -join '&') }
    if ($null -eq $corpo) { $corpo = @{} }
    $p = @{ Uri = $url; Method = 'Post'; ContentType = 'application/json'; Body = (Para-Json $corpo)
            UseBasicParsing = $true; TimeoutSec = 120 }
    if ($PS_NOVO -and $cfg.protocolo -eq 'https') { $p.SkipCertificateCheck = $true }
    $r = Invoke-WebRequest @p
    $bytes = $r.RawContentStream.ToArray()
    if ($Bruto) { return ,$bytes }
    $texto = [Text.Encoding]::UTF8.GetString($bytes)
    if ($texto.Trim()) { return $texto | ConvertFrom-Json }
    return $null
}

function Entrar-Relogio($cfg) {
    $r = Relogio $cfg 'login' @{ login = $cfg.usuario; password = (Abrir $cfg.senha) }
    if (-not $r -or -not $r.session) { throw 'O relógio recusou o usuário ou a senha.' }
    return [string]$r.session
}

function Sair-Relogio($cfg, [string]$sessao) {
    try { [void](Relogio $cfg 'logout' @{} $sessao) } catch { }
}

# ------------------------------------------------------------------ Data Worke
function Servidor($cfg, [string]$metodo, [string]$caminho, $corpo = $null) {
    $p = @{ Uri = ($cfg.servidor.TrimEnd('/') + $caminho); Method = $metodo; TimeoutSec = 120
            Headers = @{ Authorization = 'Bearer ' + (Abrir $cfg.codigo); 'User-Agent' = "ColetorDataWorke/$VERSAO" } }
    if ($null -ne $corpo) { $p.ContentType = 'application/json'; $p.Body = (Para-Json $corpo) }
    if (-not $PS_NOVO) { $p.UseBasicParsing = $true }
    return Invoke-RestMethod @p
}

function Avisar-Erro($cfg, [string]$msg) {
    try { [void](Servidor $cfg 'Post' '/api/relogio/v1/erro' @{ erro = $msg; versao = $VERSAO }) } catch { }
}

# ------------------------------------------------------------------ cadastro da equipe no relógio
function Modo-671($cfg, [string]$sessao, [byte[]]$afd) {
    try {
        $u = Relogio $cfg 'load_users' @{ limit = 1; offset = 0 } $sessao 'mode=671'
        if ($u.users -and $u.users.Count -gt 0) {
            if ($u.users[0].PSObject.Properties.Name -contains 'cpf') { return $true }
            if ($u.users[0].PSObject.Properties.Name -contains 'pis') { return $false }
        }
    } catch { }
    $texto = [Text.Encoding]::GetEncoding(28591).GetString($afd)
    if ($texto -match '(?m)^\d{9}[37]\d{4}-\d{2}-\d{2}T') { return $true }
    if ($texto -match '(?m)^\d{9}3\d{12}\d{12}') { return $false }
    return $null
}

function Cadastrar-Equipe($cfg, [string]$sessao, [byte[]]$afd) {
    $equipe = Servidor $cfg 'Get' '/api/relogio/v1/equipe'
    if (-not $equipe.pessoas -or $equipe.pessoas.Count -eq 0) { return 0 }
    $m671 = Modo-671 $cfg $sessao $afd
    if ($null -eq $m671) { Escrever 'Não deu para saber se o relógio usa CPF ou PIS; cadastro da equipe fica para a próxima.'; return 0 }
    $campo = if ($m671) { 'cpf' } else { 'pis' }
    $modo = if ($m671) { 'mode=671' } else { '' }
    $existem = @{}
    $offset = 0
    do {
        $r = Relogio $cfg 'load_users' @{ limit = 100; offset = $offset } $sessao $modo
        $lista = @($r.users)
        foreach ($u in $lista) {
            $v = $u.$campo
            if ($null -ne $v) { $existem[([string]([int64]$v)).PadLeft(11, '0')] = $true }
        }
        $offset += 100
    } while ($lista.Count -eq 100 -and $offset -lt 20000)
    $faltam = @()
    foreach ($p in $equipe.pessoas) {
        $id = [string]$p.$campo
        if ($id.Length -eq 11 -and -not $existem.ContainsKey($id)) {
            $novo = @{ name = ([string]$p.nome).Substring(0, [Math]::Min(52, ([string]$p.nome).Length)) }
            $novo[$campo] = [int64]$id
            $faltam += $novo
        }
    }
    $i = 0
    while ($i -lt $faltam.Count) {
        $lote = @($faltam[$i..([Math]::Min($i + 19, $faltam.Count - 1))])
        [void](Relogio $cfg 'add_users' @{ users = $lote } $sessao $modo)
        $i += 20
    }
    if ($faltam.Count) { Escrever ("{0} pessoa(s) da equipe cadastrada(s) no relógio. A digital é cadastrada no próprio relógio." -f $faltam.Count) }
    return $faltam.Count
}

# ------------------------------------------------------------------ uma coleta
function Coletar {
    $cfg = Ler-Config
    Preparar-Rede $cfg.relogio
    $estado = Servidor $cfg 'Get' '/api/relogio/v1/estado'
    $desde = [datetime]::ParseExact([string]$estado.desde, 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
    $sessao = ''
    try {
        try { $sessao = Entrar-Relogio $cfg }
        catch { throw ('Não consegui entrar no relógio em {0}: {1}' -f $cfg.relogio, $_.Exception.Message) }
        $serie = ''
        try { $serie = [string](Relogio $cfg 'get_about' @{} $sessao).nSerie } catch { }
        $afd = Relogio $cfg 'get_afd' @{ initial_date = @{ day = $desde.Day; month = $desde.Month; year = $desde.Year }; headerTop = $true } $sessao 'mode=671' -Bruto
        $r = Servidor $cfg 'Post' '/api/relogio/v1/afd' @{ afd_b64 = [Convert]::ToBase64String($afd); serie = $serie; versao = $VERSAO }
        Escrever ('Coleta desde {0:dd/MM/yyyy}: {1} marcação(ões) no relógio, {2} nova(s) no Data Worke, {3} CPF/PIS sem ficha.' -f `
            $desde, $r.marcacoes_no_arquivo, $r.importadas, $r.sem_cadastro)
        if ($estado.enviar_equipe) {
            try { [void](Cadastrar-Equipe $cfg $sessao $afd) }
            catch { Escrever ('Cadastro da equipe no relógio falhou: ' + $_.Exception.Message) }
        }
    } finally {
        if ($sessao) { Sair-Relogio $cfg $sessao }
    }
}

# ------------------------------------------------------------------ instalação
function E-Administrador {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Instalar-Coletor {
    if (-not $NO_WINDOWS) { throw 'A instalação é só para Windows.' }
    if (-not $Pasta) { $Pasta = $PSScriptRoot }
    if (-not (E-Administrador)) {
        Write-Host 'Pedindo permissão de administrador...'
        $argumentos = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Instalar -Pasta "{1}"' -f $PSCommandPath, $Pasta.TrimEnd('\', '.').TrimEnd('\')
        Start-Process -FilePath 'powershell.exe' -ArgumentList $argumentos -Verb RunAs -Wait
        return
    }
    $inicial = Join-Path $Pasta 'config.inicial.json'
    $velho = $null
    if (Test-Path $inicial) { $ini = Get-Content -Raw -Encoding UTF8 $inicial | ConvertFrom-Json }
    elseif (Test-Path $Config) { $velho = Ler-Config; $ini = $velho }
    else { throw 'Falta o arquivo config.inicial.json. Baixe o instalador de novo no Data Worke.' }

    Write-Host ''
    Write-Host '=== Coletor Data Worke: relógio de ponto Control iD iDClass ===' -ForegroundColor Cyan
    Write-Host ('Coletor: {0}' -f $ini.nome)
    Write-Host ''
    $cfg = [pscustomobject]@{
        servidor = [string]$ini.servidor
        codigo = if ($velho) { $velho.codigo } else { Proteger ([string]$ini.codigo) }
        nome = [string]$ini.nome; relogio = ''; usuario = 'admin'; senha = ''; protocolo = 'https'
    }
    for ($tentativa = 1; $tentativa -le 3; $tentativa++) {
        $sug = if ($velho) { " [$($velho.relogio)]" } else { '' }
        $end = (Read-Host "Endereço do relógio na rede (ex.: 192.168.0.50)$sug").Trim()
        if (-not $end -and $velho) { $end = $velho.relogio }
        $end = $end -replace '^https?://', '' -replace '/.*$', ''
        $usu = (Read-Host 'Usuário de administrador do relógio [admin]').Trim()
        if (-not $usu) { $usu = 'admin' }
        $seg = Read-Host 'Senha de administrador do relógio' -AsSecureString
        $senha = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($seg))
        $cfg.relogio = $end; $cfg.usuario = $usu; $cfg.senha = Proteger $senha
        Preparar-Rede $end
        try {
            $s = Entrar-Relogio $cfg
            $serie = ''
            try { $serie = [string](Relogio $cfg 'get_about' @{} $s).nSerie } catch { }
            Sair-Relogio $cfg $s
            Write-Host ('Relógio encontrado{0}.' -f $(if ($serie) { " (nº $serie)" } else { '' })) -ForegroundColor Green
            break
        } catch {
            Write-Host ('Não consegui entrar no relógio: {0}' -f $_.Exception.Message) -ForegroundColor Yellow
            Write-Host 'Confira o endereço (aparece no menu Rede do relógio), o usuário e a senha.'
            if ($tentativa -eq 3) { throw 'Instalação cancelada: o relógio não respondeu.' }
        }
    }
    try { [void](Servidor $cfg 'Get' '/api/relogio/v1/estado') }
    catch { throw ('O Data Worke recusou o código deste coletor ({0}). Gere um novo instalador no Data Worke.' -f $_.Exception.Message) }
    Write-Host 'Data Worke conectado.' -ForegroundColor Green

    New-Item -ItemType Directory -Force -Path $PASTA_CFG | Out-Null
    & icacls.exe $PASTA_CFG /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
    Copy-Item -Force $PSCommandPath (Join-Path $PASTA_CFG 'coletor.ps1')
    Unblock-File (Join-Path $PASTA_CFG 'coletor.ps1') -ErrorAction SilentlyContinue
    $cfg | ConvertTo-Json | Set-Content -Encoding UTF8 -Path $Config

    $acao = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument (
        '-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f (Join-Path $PASTA_CFG 'coletor.ps1'))
    $gatilhos = @(
        (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)),
        (New-ScheduledTaskTrigger -AtStartup)
    )
    $quem = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $ajustes = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $TAREFA -Action $acao -Trigger $gatilhos -Principal $quem -Settings $ajustes `
        -Description 'Busca as marcações do relógio de ponto e envia ao Data Worke a cada 15 minutos.' -Force | Out-Null
    if (Test-Path $inicial) { Remove-Item -Force $inicial }   # tinha o código do coletor em texto

    Write-Host ''
    Write-Host 'Fazendo a primeira coleta...'
    Coletar
    Write-Host ''
    Write-Host 'Pronto! O coletor vai rodar sozinho a cada 15 minutos, mesmo sem ninguém conectado.' -ForegroundColor Green
    Write-Host 'Acompanhe em Data Worke > Ponto > Relógio de ponto.'
    [void](Read-Host 'Pressione Enter para fechar')
}

function Desinstalar-Coletor {
    if (-not (E-Administrador)) {
        $argumentos = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Desinstalar' -f $PSCommandPath
        Start-Process -FilePath 'powershell.exe' -ArgumentList $argumentos -Verb RunAs -Wait
        return
    }
    Unregister-ScheduledTask -TaskName $TAREFA -Confirm:$false -ErrorAction SilentlyContinue
    if ($PASTA_CFG -and (Test-Path $PASTA_CFG)) { Remove-Item -Recurse -Force $PASTA_CFG }
    Write-Host 'Coletor removido deste computador. As marcações continuam guardadas no relógio.'
    [void](Read-Host 'Pressione Enter para fechar')
}

# ------------------------------------------------------------------ início
try {
    if ($Desinstalar) { Desinstalar-Coletor; exit 0 }
    if ($Instalar) { Instalar-Coletor; exit 0 }
    $trava = $null
    try {
        $trava = New-Object Threading.Mutex($false, 'Global\ColetorDataWorke')
        if (-not $trava.WaitOne(0)) { Escrever 'Outra coleta ainda está rodando.'; exit 0 }
    } catch [Threading.AbandonedMutexException] { } catch { $trava = $null }
    try { Coletar } finally { if ($trava) { try { $trava.ReleaseMutex() } catch { } } }
    exit 0
} catch {
    $msg = $_.Exception.Message
    Escrever ('ERRO: ' + $msg) -Tela
    if ($Instalar -or $Desinstalar) {
        if ($NO_WINDOWS) { [void](Read-Host 'Pressione Enter para fechar') }
    } else {
        try { Avisar-Erro (Ler-Config) $msg } catch { }
    }
    exit 1
}
