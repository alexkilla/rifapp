# Payments

Picking numbers and pressing **Apartar y pagar** creates an order (`/o/<code>`) that holds the numbers
for `RESERVATION_HOURS` (48 by default). Unpaid orders expire and their numbers go back on sale. Only
paid tickets take part in the draw.

On the order page the buyer can pay with:

| Method | How it's confirmed |
| --- | --- |
| **Mercado Pago** (credit/debit card, OXXO cash slip, anything else the account accepts) | Automatically. Mercado Pago calls `/webhooks/mercadopago`; the app then fetches the payment from Mercado Pago's API and checks the order code and amount before marking the order paid. The buyer coming back from Mercado Pago triggers the same check. |
| **SPEI transfer** to the organizer's CLABE, with the order code as the *concepto* | The buyer sends the receipt by WhatsApp; the organizer presses **Marcar pagado** on the raffle's **Pagos y pedidos** page (`/r/<slug>/admin`). |

The organizer enters CLABE, bank, account holder and WhatsApp number when creating the raffle, or later
on **Pagos y pedidos**.

## Setting up Mercado Pago

1. In [Mercado Pago Developers](https://www.mercadopago.com.mx/developers/panel/app), create an
   application (Checkout Pro / online payments).
2. Copy the **production access token** into `MP_ACCESS_TOKEN`. For trying it out, use the test
   credentials and [test cards](https://www.mercadopago.com.mx/developers/es/docs/checkout-pro/integration-test/test-cards).
3. Under **Webhooks > Configurar notificaciones**, set the URL to
   `https://<your domain>/webhooks/mercadopago`, tick **Pagos**, save, and copy the secret into
   `MP_WEBHOOK_SECRET`.

Without `MP_ACCESS_TOKEN` the Mercado Pago option isn't shown and buyers can only pay by SPEI.

Every card and OXXO payment lands in the one Mercado Pago account behind `MP_ACCESS_TOKEN`. So by
default only raffles created by the admins (`ADMIN_EMAILS`) offer it; other organizers' raffles take
SPEI transfers to their own CLABE, which is then required when they create a raffle. Set
`CARD_PAYMENTS_FOR=all` to offer card and OXXO on every raffle. Mercado
Pago only sends notifications to a public `https` `APP_URL`.

## OXXO and late payments

An OXXO slip can be paid until 2 hours before the hold ends (Mercado Pago refunds payments made after
the slip expires). If a payment still arrives after the order expired:

- if nobody took the numbers, the order becomes paid and keeps them;
- if they were sold again, the order shows as **Reembolsar** on the organizer page, and the organizer
  refunds it from Mercado Pago.
