/* static/js/subscriptions/checkout.js */
document.addEventListener('DOMContentLoaded', () => {
  const form = document.getElementById('checkoutForm');
  const btn = document.getElementById('confirmBtn');
  const label = document.getElementById('btnLabel');
  const spinner = document.getElementById('btnSpinner');
  const error = document.getElementById('checkoutError');
  let activeCheckout = false;

  if (form && btn) {
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (activeCheckout || btn.disabled) return;
      activeCheckout = true;
      if (error) {
        error.hidden = true;
        error.textContent = '';
      }
      setBusy('Creating test order…');

      const csrf = form.querySelector('[name="csrfmiddlewaretoken"]')?.value || '';
      try {
        const response = await fetch(form.action, {
          method: 'POST',
          headers: { 'X-CSRFToken': csrf, 'X-Requested-With': 'XMLHttpRequest' },
          body: new FormData(form),
          credentials: 'same-origin',
        });
        const order = await response.json();
        if (!response.ok) throw new Error(order.error || 'Could not start the Razorpay test payment.');
        if (typeof Razorpay === 'undefined') {
          await reportAbort(order.abort_url, csrf, 'failed', 'Razorpay Checkout script failed to load in browser.');
          throw new Error('Razorpay Checkout did not load. Check your connection and retry.');
        }

        let handlerInvoked = false;
        let failureReported = false;
        setBusy('Complete payment in Razorpay…');

        const checkout = new Razorpay({
          key: order.key_id,
          amount: order.amount,
          currency: order.currency,
          name: order.name,
          description: order.description,
          order_id: order.order_id,
          prefill: order.prefill || undefined,
          theme: { color: '#06b6d4' },
          handler: async (result) => {
            handlerInvoked = true;
            setBusy('Verifying payment with Razorpay…');
            try {
              const body = new URLSearchParams({
                razorpay_order_id: result.razorpay_order_id,
                razorpay_payment_id: result.razorpay_payment_id,
                razorpay_signature: result.razorpay_signature,
              });
              const verified = await fetch(order.verify_url, {
                method: 'POST',
                headers: {
                  'Content-Type': 'application/x-www-form-urlencoded',
                  'X-CSRFToken': csrf,
                  'X-Requested-With': 'XMLHttpRequest',
                },
                body,
                credentials: 'same-origin',
              });
              const outcome = await verified.json();
              if (!verified.ok) {
                throw new Error(outcome.error || 'Payment verification failed.');
              }
              window.location.assign(outcome.status_url);
            } catch (verifyError) {
              showError(verifyError.message);
            }
          },
          modal: {
            ondismiss: async () => {
              if (handlerInvoked || failureReported) return;
              await reportAbort(order.abort_url, csrf, 'cancelled', 'Payment cancelled by user before completion.');
              showError('Payment cancelled. No amount was charged.');
            },
          },
        });

        checkout.on('payment.failed', async (result) => {
          failureReported = true;
          const desc = result?.error?.description || 'The test payment failed. Please try again.';
          const payId = result?.error?.metadata?.payment_id || '';
          await reportAbort(order.abort_url, csrf, 'failed', desc, payId);
          showError(`Payment failed: ${desc}`);
        });

        checkout.open();
      } catch (requestError) {
        showError(requestError.message);
      }
    });
  }

  async function reportAbort(abortUrl, csrf, outcome, reason, paymentId = '') {
    if (!abortUrl) return;
    try {
      const body = new URLSearchParams({
        outcome,
        reason,
        razorpay_payment_id: paymentId,
      });
      await fetch(abortUrl, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/x-www-form-urlencoded',
          'X-CSRFToken': csrf,
          'X-Requested-With': 'XMLHttpRequest',
        },
        body,
        credentials: 'same-origin',
      });
    } catch (_) {
      /* ignore network hiccup on abort logging */
    }
  }

  function setBusy(text) {
    btn.disabled = true;
    if (label) label.classList.add('hidden');
    if (spinner) {
      spinner.textContent = text;
      spinner.classList.remove('hidden');
    }
  }

  function resetButton() {
    activeCheckout = false;
    btn.disabled = false;
    if (label) label.classList.remove('hidden');
    if (spinner) {
      spinner.textContent = 'Processing…';
      spinner.classList.add('hidden');
    }
  }

  function showError(message) {
    if (error) {
      error.textContent = message;
      error.hidden = false;
    } else {
      window.alert(message);
    }
    resetButton();
  }
});
