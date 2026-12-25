export interface PaymentRequest {
  id: string;
  customerId: string;
  merchantId: string;
  amount: string;
  currency: string;
}

export async function createPayment(req: PaymentRequest): Promise<{ id: string; status: string }> {
  const res = await fetch("/payments", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: req.id, customer_id: req.customerId, merchant_id: req.merchantId,
      amount: req.amount, currency: req.currency }),
  });
  if (!res.ok) throw new Error(`payment failed: ${res.status}`);
  return res.json();
}

export function formatAmount(amount: string, currency: string): string {
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(Number(amount));
}
