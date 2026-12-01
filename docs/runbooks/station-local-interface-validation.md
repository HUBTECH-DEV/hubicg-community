# Validação da interface local da Station

## Escopo seguro

Use somente pacote, diretório e contas de laboratório. Não informe token, senha,
cookie, chave ou URL autenticada. A interface não contém campo de segredo e os
logins continuam nos clientes oficiais.

## Gate automatizado

```sh
PYTHONPATH=src python3 -m unittest tests.test_station_interface -v
PYTHONPATH=src python3 -m unittest tests.test_station_lifecycle -v
make station-test
make check
```

`tests.test_station_interface` monta um release ZIP local a partir da fixture
pública, usa alvo temporário e registra o fluxo:

1. diagnóstico e plano não escrevem no alvo;
2. envelope diferente de `hubicg.station.answers/1` é recusado;
3. confirmação explícita autoriza um único apply;
4. artefato alterado depois da confirmação invalida o plano antes da escrita;
5. o motor emite somente `hubicg.station.event/1` e instala no alvo descartável;
6. probes sintéticos de laboratório não deixam identidade, segredo, comando ou
   transporte bruto no estado da interface.

## Percurso visual local

```sh
PYTHONPATH=src python3 -m hubicg.station_interface --port 8765
```

Abra `http://127.0.0.1:8765/` e verifique:

1. navegação completa por teclado, foco visível e anúncios `aria-live`;
2. diagnóstico com alvo temporário inexistente;
3. plano de instalação com manifesto e artefato de laboratório;
4. revisão dos hashes e efeitos antes de marcar a confirmação;
5. confirmação e apply uma única vez;
6. novo diagnóstico mostrando versão, revisão, backups e drift;
7. matriz de contas e integrações sem identidade, endpoint ou segredo;
8. comandos oficiais apenas como orientação copiável, sem execução automática;
9. layout em largura estreita e tema claro/escuro.

Encerrar o servidor remove planos e confirmações ainda na memória.

## Evidência que ainda exige homologação humana

- leitor de tela real e tecnologias assistivas;
- navegadores suportados em Windows, Linux e macOS;
- login real somente com contas de laboratório das quatro superfícies;
- pacotes nativos e aceitação real de Windows/Linux/macOS;
- aplicação e carregamento de instruções por cada runtime oficial;
- qualquer política Enterprise ou vínculo de dispositivo.
