# PolyTrail

Copy trades from top Polymarket wallets automatically. Includes a real-time web dashboard for monitoring, manual trading, and configuration.

**[Español](#español)** | **[English](#english)**

---

<a id="english"></a>

## What is this?

A bot that watches Polymarket wallets you choose and automatically mirrors their trades on your own wallet. It comes with:

- **Automated copy trading** — detects buys and sells from followed wallets and replicates them
- **Web dashboard** — real-time GUI to monitor positions, P&L, trade history, and manage everything
- **Manual trading** — search any Polymarket market and buy/sell directly from the GUI
- **Auto-claim** — automatically redeems winnings from resolved markets
- **Discord alerts** — get notified on every buy, sell, win, and loss

## Features

### Copy Trading Bot (`src/copytrail.py`)
- Monitors multiple wallets simultaneously with configurable bet amounts per wallet
- Configurable price multipliers by price bracket (e.g., bet 2x more on markets priced 10-20%)
- Duplicate trade prevention (won't re-buy markets you already own)
- Historical trade protection (ignores all trades before the bot starts — only copies new trades)
- Copy sells: when the followed wallet sells, you sell too (optional per wallet)
- Smart sell validation: only sells if the position was originally copied from the same wallet
- Dry run mode for testing without real money
- Max price filter and market exclusion list
- On-chain approval management (CTF + USDC contracts)
- Multi-RPC fallback for Polygon blockchain calls
- Discord webhook alerts with color-coded channels (buys/sells/claims/losses)

### Web Dashboard (`app_copytrail.py`)
- **Dashboard tab**: Balance, positions value, total portfolio value, global P&L, realized P&L, win rate, P&L chart over time, performance breakdown by followed wallet
- **Positions tab**: All open positions with current prices, unrealized P&L, sell buttons, close loss buttons (on-chain redemption for resolved markets), hide buttons
- **Manual Trade tab**: Search any market by URL, slug, or text. Buy/sell any outcome with custom amounts. Supports events with multiple sub-markets
- **History tab**: Complete trade history with entry/exit times, amounts, and P&L
- **Config tab**: View followed wallets, settings, run CTF approvals manually
- Auto-refreshes every 10 seconds
- Dark theme

### Auto-Claim Service (`scripts/copytrail_claim.py`)
- Runs every 30 minutes checking for resolved markets
- Automatically redeems winning positions on-chain
- Clears stuck transactions before claiming
- Discord alerts on successful claims

## Requirements

- Python 3.10+
- A Polygon wallet with USDC.e funded
- A Polymarket account or a wallet

## Quick Start

### 1. Clone and install

```bash
git clone https://github.com/YOUR_USER/polytrail.git
cd polytrail
pip install -r requirements.txt
```

### 2. Configure your wallet

Edit `.env` and fill in your wallet address and private key:

```
COPYTRAIL_WALLET_ADDRESS=0xYourWalletAddress
COPYTRAIL_PRIVATE_KEY=0xYourPrivateKey
```

Then run the credential setup script to derive your Polymarket API keys:

```bash
python scripts/derive_creds.py
```

This will automatically connect to Polymarket, derive (or create) your CLOB API credentials, and save them to `.env`.

### 3. Add wallets to follow

Edit `config/copytrail.json`:

```json
{
  "wallets": [
    {
      "address": "0xWalletAddressToFollow",
      "name": "TraderName",
      "enabled": true,
      "bet_amount": 10,
      "copy_sells": true
    }
  ]
}
```

You can find wallet addresses on [Polymarket leaderboard](https://polymarket.com/leaderboard) or from individual profiles.

| Field | Description |
|-------|-------------|
| `address` | Polygon wallet address of the trader to follow |
| `name` | Friendly name (shown in logs and dashboard) |
| `enabled` | `true` to actively copy, `false` to pause |
| `bet_amount` | Base amount in USDC to bet per trade |
| `copy_sells` | `true` to also copy sell signals |

### 4. Run

**Start the bot (headless, copies trades automatically):**
```bash
python src/copytrail.py
```

**Start the web dashboard (port 8081):**
```bash
python app_copytrail.py
```

Open `http://localhost:8081` in your browser.

**Start the auto-claim service:**
```bash
python scripts/copytrail_claim.py
```

### 5. Test with dry run

Set `"dry_run": true` in `config/copytrail.json` under `settings`. The bot will log all detected trades without executing real transactions.

## Configuration Reference

### config/copytrail.json

```json
{
  "wallets": [ ... ],
  "settings": {
    "poll_interval": 5,
    "dry_run": true,
    "starting_balance": 100
  },
  "filters": {
    "max_price": 0.95,
    "excluded_markets": []
  },
  "price_multipliers": {
    "0-10": 1.0,
    "10-20": 1.0,
    "20-30": 1.0,
    "30-40": 1.0,
    "40-50": 1.0,
    "50-60": 1.0,
    "60-70": 1.0,
    "70-80": 1.0,
    "80-90": 1.0,
    "90-100": 1.0
  }
}
```

| Setting | Description |
|---------|-------------|
| `poll_interval` | Seconds between checks for new trades (default: 5) |
| `dry_run` | `true` = log only, `false` = execute real trades |
| `starting_balance` | Your initial USDC balance, used to calculate global P&L |
| `max_price` | Skip markets priced above this (e.g., 0.95 = skip >95%) |
| `excluded_markets` | List of market slugs to never trade |
| `price_multipliers` | Multiply `bet_amount` by this factor based on the market's current price bracket. E.g., set `"10-20": 2.0` to double the bet on markets priced 10-20% |

### Discord Webhooks

Set these in `.env` to receive alerts. Each channel gets a different webhook so you can route them to separate Discord channels:

| Variable | Alert type |
|----------|------------|
| `COPYTRAIL_WEBHOOK_BUYS` | New positions opened |
| `COPYTRAIL_WEBHOOK_SELLS` | Positions closed with profit |
| `COPYTRAIL_WEBHOOK_CLAIMS` | Winnings redeemed on-chain |
| `COPYTRAIL_WEBHOOK_LOSSES` | Positions closed at a loss |

All webhooks are optional. Leave empty to disable alerts.

## Dashboard Guide

### Dashboard Tab
Shows your portfolio overview at a glance:
- **Current Balance**: USDC in your wallet (not in positions)
- **Positions Value**: Total current value of all open positions
- **Total Value**: Balance + Positions Value
- **Global P&L**: Total Value minus Starting Balance
- **Realized P&L**: Sum of all closed trade profits/losses
- **Win Rate**: Percentage of profitable closed trades
- **P&L Chart**: Visual history of your global P&L over time
- **Performance by Wallet**: Table showing trades, wins, losses, and net P&L per followed wallet

### Positions Tab
Lists all open positions with live prices. Actions:
- **SELL**: Market sell the position at current price
- **CLOSE**: For positions worth <3% — redeems tokens on-chain (for resolved losing markets)
- **Hide** (eye icon): Remove from the GUI without selling (useful for stuck/dust positions)

### Manual Trade Tab
Trade any market directly:
1. Paste a Polymarket URL, slug, or search text
2. Click **Search** — the market info loads with current prices
3. For events with multiple markets, click to select one
4. Choose **Yes** or **No**, set amount, click **BUY** or **SELL**

### History Tab
Shows all closed trades sorted by exit time, with entry price, exit price, amount spent, amount received, and P&L.

### Config Tab
View current configuration: followed wallets (with status badges), settings, and a button to manually trigger CTF contract approvals.

## VPS / Cloud Deployment

### 1. Upload to server

```bash
scp -r polytrail/ root@your-server:/opt/polytrail
```

### 2. Install dependencies

```bash
cd /opt/polytrail
pip install -r requirements.txt
```

### 3. Configure

```bash
# Edit .env with your credentials
nano .env

# Derive API keys
python scripts/derive_creds.py

# Edit config
nano config/copytrail.json
```

### 4. Install systemd services

```bash
cp deploy/copytrail.service /etc/systemd/system/
cp deploy/copytrail-gui.service /etc/systemd/system/
cp deploy/copytrail-claim.service /etc/systemd/system/

systemctl daemon-reload
systemctl enable copytrail copytrail-gui copytrail-claim
systemctl start copytrail copytrail-gui copytrail-claim
```

### 5. Monitor

```bash
# Bot logs
journalctl -u copytrail -f

# GUI logs
journalctl -u copytrail-gui -f

# Claim service logs
journalctl -u copytrail-claim -f

# Status
systemctl status copytrail copytrail-gui copytrail-claim
```

The dashboard will be available at `http://your-server-ip:8081`.

## How It Works

1. The bot polls the Polymarket Activity API every N seconds for each followed wallet
2. On first check for a wallet, it records the latest trade timestamp and skips all historical trades
3. When a new BUY is detected:
   - Checks if you already own that market (prevents duplicates)
   - Checks price filter (max_price) and excluded markets
   - Checks your USDC balance vs bet amount (with price multiplier)
   - Executes a market buy order on Polymarket's CLOB
   - Records the position locally and sends a Discord alert
4. When a new SELL is detected (if `copy_sells` is enabled):
   - Verifies you have a real position on-chain
   - Verifies the position was originally copied from the same wallet
   - Queries actual shares from the blockchain
   - Executes a market sell and records P&L
5. The auto-claim service runs independently, checking for resolved markets and redeeming winnings on-chain

## Security Notes

- **Never share your `.env` file** — it contains your private key
- The `.gitignore` excludes state files and logs but NOT `.env` itself — be careful if you fork this repo
- The bot only needs USDC.e on Polygon. Don't keep more than you're willing to risk
- Use `dry_run: true` first to verify everything works before going live
- The bot uses dynamic gas pricing (network price + 20-30% premium) — never hardcoded values

## License

MIT

---

<a id="español"></a>

## Español

# PolyTrail

Copia trades de las mejores wallets de Polymarket automáticamente. Incluye un dashboard web en tiempo real para monitorear, tradear manualmente y configurar todo.

## ¿Qué es?

Un bot que vigila wallets de Polymarket que elijas y replica automáticamente sus trades en tu propia wallet. Incluye:

- **Copy trading automático** — detecta compras y ventas de wallets seguidas y las replica
- **Dashboard web** — GUI en tiempo real para monitorear posiciones, P&L, historial y gestionar todo
- **Trading manual** — busca cualquier mercado de Polymarket y compra/vende directamente desde el GUI
- **Auto-claim** — reclama ganancias automáticamente cuando los mercados se resuelven
- **Alertas Discord** — notificaciones de cada compra, venta, ganancia y pérdida

## Funcionalidades

### Bot de Copy Trading (`src/copytrail.py`)
- Monitorea múltiples wallets simultáneamente con montos configurables por wallet
- Multiplicadores de apuesta por rango de precio (ej: apostar 2x más en mercados de 10-20%)
- Prevención de trades duplicados (no recompra mercados que ya tienes)
- Protección contra trades históricos (ignora todos los trades anteriores al inicio del bot)
- Copia ventas: cuando la wallet seguida vende, tú vendes también (opcional por wallet)
- Validación de ventas: solo vende si la posición fue copiada de la misma wallet
- Modo dry run para probar sin dinero real
- Filtro de precio máximo y lista de exclusión de mercados
- Gestión automática de aprobaciones on-chain (contratos CTF + USDC)
- Fallback multi-RPC para llamadas a la blockchain de Polygon
- Alertas Discord con canales por color (compras/ventas/claims/pérdidas)

### Dashboard Web (`app_copytrail.py`)
- **Tab Dashboard**: Balance, valor de posiciones, valor total, P&L global, P&L realizado, win rate, gráfico de P&L, rendimiento por wallet seguida
- **Tab Posiciones**: Todas las posiciones abiertas con precios actuales, P&L no realizado, botones de venta, cierre de pérdidas (redención on-chain), y ocultar
- **Tab Trade Manual**: Busca cualquier mercado por URL, slug o texto. Compra/vende con montos personalizados. Soporta eventos con múltiples sub-mercados
- **Tab Historial**: Historial completo de trades con tiempos, montos y P&L
- **Tab Config**: Ver wallets seguidas, settings, botón de aprobaciones CTF
- Se actualiza automáticamente cada 10 segundos
- Tema oscuro

### Servicio Auto-Claim (`scripts/copytrail_claim.py`)
- Ejecuta cada 30 minutos buscando mercados resueltos
- Reclama automáticamente posiciones ganadoras on-chain
- Limpia transacciones atoradas antes de reclamar
- Alertas Discord en claims exitosos

## Requisitos

- Python 3.10+
- Una wallet Polygon con USDC.e
- Una cuenta Polymarket vinculada a esa wallet (debe haber tradeado al menos una vez)

## Inicio Rápido

### 1. Clonar e instalar

```bash
git clone https://github.com/TU_USUARIO/polytrail.git
cd polytrail
pip install -r requirements.txt
```

### 2. Configurar tu wallet

Edita `.env` y llena tu dirección de wallet y private key:

```
COPYTRAIL_WALLET_ADDRESS=0xTuDireccion
COPYTRAIL_PRIVATE_KEY=0xTuPrivateKey
```

Luego ejecuta el script de configuración para derivar tus API keys de Polymarket:

```bash
python scripts/derive_creds.py
```

Esto se conecta a Polymarket, deriva (o crea) tus credenciales CLOB API, y las guarda en `.env`.

### 3. Agregar wallets a seguir

Edita `config/copytrail.json`:

```json
{
  "wallets": [
    {
      "address": "0xDireccionDelTrader",
      "name": "NombreDelTrader",
      "enabled": true,
      "bet_amount": 10,
      "copy_sells": true
    }
  ]
}
```

Puedes encontrar direcciones de wallet en el [leaderboard de Polymarket](https://polymarket.com/leaderboard) o en perfiles individuales.

| Campo | Descripción |
|-------|-------------|
| `address` | Dirección Polygon del trader a seguir |
| `name` | Nombre amigable (se muestra en logs y dashboard) |
| `enabled` | `true` para copiar activamente, `false` para pausar |
| `bet_amount` | Monto base en USDC por trade |
| `copy_sells` | `true` para copiar también las ventas |

### 4. Ejecutar

**Iniciar el bot (headless, copia trades automáticamente):**
```bash
python src/copytrail.py
```

**Iniciar el dashboard web (puerto 8081):**
```bash
python app_copytrail.py
```

Abre `http://localhost:8081` en tu navegador.

**Iniciar el servicio auto-claim:**
```bash
python scripts/copytrail_claim.py
```

### 5. Probar con dry run

Pon `"dry_run": true` en `config/copytrail.json` dentro de `settings`. El bot registrará todos los trades detectados sin ejecutar transacciones reales.

## Referencia de Configuración

### config/copytrail.json

| Setting | Descripción |
|---------|-------------|
| `poll_interval` | Segundos entre chequeos de nuevos trades (default: 5) |
| `dry_run` | `true` = solo log, `false` = ejecutar trades reales |
| `starting_balance` | Tu balance inicial en USDC, usado para calcular P&L global |
| `max_price` | Ignorar mercados con precio superior (ej: 0.95 = ignorar >95%) |
| `excluded_markets` | Lista de slugs de mercados a no tradear nunca |
| `price_multipliers` | Multiplicador del `bet_amount` según rango de precio del mercado. Ej: `"10-20": 2.0` duplica la apuesta en mercados de 10-20% |

### Webhooks de Discord

Configura en `.env`. Cada canal usa un webhook separado para poder enrutarlos a diferentes canales de Discord:

| Variable | Tipo de alerta |
|----------|---------------|
| `COPYTRAIL_WEBHOOK_BUYS` | Nuevas posiciones abiertas |
| `COPYTRAIL_WEBHOOK_SELLS` | Posiciones cerradas con ganancia |
| `COPYTRAIL_WEBHOOK_CLAIMS` | Ganancias reclamadas on-chain |
| `COPYTRAIL_WEBHOOK_LOSSES` | Posiciones cerradas con pérdida |

Todos son opcionales. Dejar vacío para desactivar alertas.

## Guía del Dashboard

### Tab Dashboard
Vista general del portafolio:
- **Current Balance**: USDC en tu wallet (no invertido)
- **Positions Value**: Valor actual total de posiciones abiertas
- **Total Value**: Balance + Valor de Posiciones
- **Global P&L**: Total Value menos Starting Balance
- **Realized P&L**: Suma de ganancias/pérdidas de trades cerrados
- **Win Rate**: Porcentaje de trades cerrados con ganancia
- **Gráfico P&L**: Historial visual del P&L global
- **Performance by Wallet**: Tabla con trades, wins, losses y P&L neto por wallet seguida

### Tab Posiciones
Lista de posiciones abiertas con precios en vivo. Acciones:
- **SELL**: Vende la posición a precio de mercado
- **CLOSE**: Para posiciones con valor <3% — redime tokens on-chain (mercados resueltos perdidos)
- **Ocultar** (icono ojo): Quita del GUI sin vender (útil para posiciones atascadas)

### Tab Trade Manual
Tradea cualquier mercado directamente:
1. Pega una URL de Polymarket, slug, o texto de búsqueda
2. Click **Search** — se carga la info del mercado con precios actuales
3. Para eventos con múltiples mercados, click para seleccionar uno
4. Elige **Yes** o **No**, pon el monto, click **BUY** o **SELL**

### Tab Historial
Muestra todos los trades cerrados ordenados por fecha de salida, con precio de entrada/salida, monto gastado, monto recibido y P&L.

### Tab Config
Ver configuración actual: wallets seguidas (con badges de estado), settings, y botón para ejecutar aprobaciones CTF manualmente.

## Despliegue en VPS / Cloud

### 1. Subir al servidor

```bash
scp -r polytrail/ root@tu-servidor:/opt/polytrail
```

### 2. Instalar dependencias

```bash
cd /opt/polytrail
pip install -r requirements.txt
```

### 3. Configurar

```bash
# Editar .env con tus credenciales
nano .env

# Derivar API keys
python scripts/derive_creds.py

# Editar config
nano config/copytrail.json
```

### 4. Instalar servicios systemd

```bash
cp deploy/copytrail.service /etc/systemd/system/
cp deploy/copytrail-gui.service /etc/systemd/system/
cp deploy/copytrail-claim.service /etc/systemd/system/

systemctl daemon-reload
systemctl enable copytrail copytrail-gui copytrail-claim
systemctl start copytrail copytrail-gui copytrail-claim
```

### 5. Monitorear

```bash
# Logs del bot
journalctl -u copytrail -f

# Logs del GUI
journalctl -u copytrail-gui -f

# Logs del claim
journalctl -u copytrail-claim -f

# Estado
systemctl status copytrail copytrail-gui copytrail-claim
```

El dashboard estará disponible en `http://ip-de-tu-servidor:8081`.

## Cómo Funciona

1. El bot consulta la API de Actividad de Polymarket cada N segundos por cada wallet seguida
2. En el primer chequeo de una wallet, registra el timestamp del último trade e ignora todo el historial
3. Cuando detecta un BUY nuevo:
   - Verifica que no tengas ya esa posición (previene duplicados)
   - Aplica filtro de precio (max_price) y mercados excluidos
   - Verifica tu balance USDC vs monto de apuesta (con multiplicador de precio)
   - Ejecuta una orden market buy en el CLOB de Polymarket
   - Registra la posición localmente y envía alerta Discord
4. Cuando detecta un SELL nuevo (si `copy_sells` está activo):
   - Verifica que tengas una posición real on-chain
   - Verifica que la posición fue copiada de la misma wallet
   - Consulta shares reales desde la blockchain
   - Ejecuta market sell y registra P&L
5. El servicio auto-claim corre independientemente, buscando mercados resueltos y reclamando ganancias on-chain

## Notas de Seguridad

- **Nunca compartas tu archivo `.env`** — contiene tu private key
- El `.gitignore` excluye archivos de estado y logs pero NO el `.env` en sí — ten cuidado si haces fork
- El bot solo necesita USDC.e en Polygon. No mantengas más de lo que estés dispuesto a arriesgar
- Usa `dry_run: true` primero para verificar que todo funciona antes de ir en vivo
- El bot usa gas dinámico (precio de red + 20-30% de premium) — nunca valores hardcodeados

## Licencia

MIT
