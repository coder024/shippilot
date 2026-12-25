import { useState } from "react";
import { createPayment, formatAmount } from "./api";

export function Checkout({ cartTotal, currency }: { cartTotal: string; currency: string }) {
  const [status, setStatus] = useState<"idle" | "paying" | "done" | "error">("idle");

  async function pay() {
    setStatus("paying");
    try {
      await createPayment({ id: crypto.randomUUID(), customerId: "c1", merchantId: "m1",
        amount: cartTotal, currency });
      setStatus("done");
    } catch {
      setStatus("error");
    }
  }

  return (
    <section aria-label="checkout">
      <p data-testid="total">Total: {formatAmount(cartTotal, currency)}</p>
      <button onClick={pay} disabled={status === "paying"}>Pay now</button>
      {status === "done" && <p role="status">Payment complete</p>}
      {status === "error" && <p role="alert">Payment failed, please try again</p>}
    </section>
  );
}
