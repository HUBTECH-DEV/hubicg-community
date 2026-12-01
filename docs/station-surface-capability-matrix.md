# Matriz de capacidade das quatro superfícies 3S

Esta matriz descreve o que a interface Community consegue observar ou orientar.
Ela não é evidência de uma conta específica; o estado atual aparece somente no
probe local. `Não comprovado` significa que a I02 não recebeu evidência do
runtime oficial e não promove o estado por inferência.

| Superfície | Conta | Sessões | Skills | Agentes HubICG | GitHub | MCP |
|---|---|---|---|---|---|---|
| Codex CLI | estado pelo cliente oficial; login pelo fluxo oficial | runtime oficial externo; sem runtime novo | inventário local; aplicação e carga não comprovadas | papéis públicos versionados; carga não comprovada | conta separada via `gh`; não inferida do Codex | inventário local de nomes; configuração não prova conexão |
| ChatGPT Desktop | aplicativo detectável; conta/login não verificáveis por esta interface | runtime oficial externo | não comprovado | não comprovado | não comprovado | não comprovado por adaptador estável desta entrega |
| Claude Code CLI | estado pelo cliente oficial; login pelo fluxo oficial | runtime oficial externo; sem runtime novo | inventário local; aplicação e carga não comprovadas | papéis públicos versionados; carga não comprovada | conta separada via `gh`; não inferida do Claude | orientação manual; conexão não sondada automaticamente |
| Claude Desktop | aplicativo detectável; conta/login não verificáveis por esta interface | runtime oficial externo | não comprovado | não comprovado | não comprovado | orientação manual; conexão não sondada automaticamente |

## Interpretação dos quatro estados

| Estado | O que conta como evidência na I02 | O que não conta |
|---|---|---|
| Instalado | binário oficial encontrado, aplicativo registrado ou inventário público local presente | login, execução anterior ou arquivo privado copiado |
| Instrução aplicada | evento explícito do consumidor que identifique instrução e alvo | presença do arquivo ou sucesso de login |
| Carregamento observado | evento do runtime oficial que identifique o carregamento | configuração listada ou declaração do usuário |
| Política aplicada | decisão emitida por mecanismo de política ativo e identificável | modo Enterprise proposto, configuração local ou login |

Nesta entrega, os três últimos estados permanecem independentes e normalmente
`Não comprovado`. A política Enterprise e a ADR-017 estão fora do escopo.
