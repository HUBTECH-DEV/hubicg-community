# Interface local de configuração da Station

Status: implementação Community da I02. O empacotamento nativo e a ADR-017 não
fazem parte desta entrega.

## Objetivo e limites

A interface local conduz diagnóstico, plano, confirmação e manutenção usando o
mesmo motor `hubicg.station_installer` da CLI. Ela não reimplementa validação de
pacote, staging, backup, transação, rollback ou remoção. Os eventos consumidos
continuam em `hubicg.station.event/1` e a confirmação humana usa o envelope
`hubicg.station.answers/1`.

Também apresenta evidência mínima, por superfície e integração, para contas,
sessões, skills, agentes públicos HubICG, GitHub e MCP. A interface não cria um
runtime de sessões, não aplica política Enterprise, não captura segredo e não
declara conexão onde só há configuração local.

```text
navegador em loopback
  -> adaptador HTTP local + CSRF
      -> subprocesso Python sem shell
          -> hubicg.station_installer
              -> event/1
      -> probes oficiais somente leitura
          -> estado mínimo; saída bruta descartada
```

## Fluxo de manutenção

1. `diagnose` chama o modo read-only do motor. Não cria alvo, log, staging ou
   backup.
2. `plan` chama `plan <operation>` e guarda em memória uma impressão digital
   dos dados determinísticos de `run_start`, `step_end` e `run_end`.
3. `confirm` exige `hubicg.station.answers/1` com
   `station.planConfirmed=true`. A confirmação expira em dez minutos e o token
   retornado é de uso único.
4. `apply` consome o token, recalcula o plano e compara sua impressão digital.
   Mudança de artefato, manifesto, revisão de estado, backup ou efeito recusa a
   operação e exige novo plano. Só então o adaptador chama a operação mutável.
5. O motor volta a verificar manifesto, tamanho e SHA-256 do artefato antes de
   abrir ou extrair, depois verifica o manifesto interno e os arquivos.

A confirmação fica somente na memória do processo. Não há credencial nem
segredo no envelope de respostas.

## API local

| Recurso | Modo | Efeito |
|---|---|---|
| `GET /api/capabilities` | leitura | executa probes locais, retém somente estado mínimo |
| `GET /api/diagnose` | leitura | conduz `diagnose` do motor |
| `POST /api/plan` | leitura | conduz `plan` e cria ID vinculado à evidência |
| `POST /api/confirm` | memória | registra confirmação `answers/1` temporária |
| `POST /api/apply` | mutável | replaneja, compara e conduz a operação confirmada |

O servidor aceita somente `127.0.0.1`, `::1` ou `localhost`, usa token CSRF por
processo, limita o corpo JSON a 64 KiB, não habilita CORS, bloqueia frames e
envia `Cache-Control: no-store`. Argumentos são uma lista fixa de subprocesso;
nenhum valor passa por shell.

## Evidência por integração

Cada linha mantém quatro dimensões independentes:

- `installed`: executável, aplicativo ou inventário local observado;
- `instructionApplied`: aplicação de instrução comprovada por evidência própria;
- `loadingObserved`: carregamento comprovado pelo runtime oficial;
- `policyApplied`: política ativa comprovada por mecanismo próprio.

Instalação ou login nunca promovem automaticamente as outras dimensões. Na
I02, ausência de evidência de runtime permanece `unknown`; política ativa não é
aplicada. Consulte a
[matriz das quatro superfícies](../station-surface-capability-matrix.md).

Os probes oficiais são:

| Integração | Probe somente leitura | Encaminhamento manual |
|---|---|---|
| Codex CLI | `codex login status` | `codex login` |
| Claude Code | `claude auth status --json` | `claude auth login` |
| GitHub CLI | `gh auth status --active` | `gh auth login` |
| MCP no Codex | `codex mcp list --json` | `codex mcp list` |

O adaptador descarta stdout de conta. Para MCP retém somente nomes saneados de
servidor, nunca transporte, comando, argumentos, diretório, ambiente ou
endpoint. A detecção de aplicativo Desktop prova apenas registro local; não
prova login, organização ou carregamento de instrução.

## Execução

Após instalar o pacote Community:

```sh
hubicg-station-interface --open
```

No checkout:

```sh
PYTHONPATH=src python3 -m hubicg.station_interface --open
```

O ativo HTML é empacotado em `hubicg/station_ui/index.html` e não carrega
scripts, fontes ou estilos externos.
