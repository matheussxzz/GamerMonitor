# GamerMonitor

Monitor de CPU, GPU e RAM na bandeja do Windows, com visual gamer.

- 3 ícones na bandeja com a porcentagem ao vivo (vermelho acima de 90%)
- Clique em um ícone: painel com uso total, gráfico de 90 s e os programas que mais consomem
- Botão **FINALIZAR** em cada programa (com confirmação; processos essenciais do Windows são bloqueados)
- Clique direito: *Iniciar com o Windows* e *Sair*

GPU: uso total via NVML (NVIDIA); uso por programa via contadores "GPU Engine" do Windows (qualquer fabricante).

## Rodar a partir do código

```powershell
pip install -r requirements.txt
pythonw gamer_monitor.py
```

## Gerar o .exe portátil

```powershell
pip install pyinstaller
pyinstaller --onefile --windowed --name GamerMonitor gamer_monitor.py
```

O executável fica em `dist/GamerMonitor.exe`.

## Privacidade e segurança

- Não acessa a internet, não coleta nem envia dados.
- Não precisa de administrador. "Iniciar com o Windows" grava só em `HKCU\...\CurrentVersion\Run` (do próprio usuário).
- Apenas uma instância roda por vez.
