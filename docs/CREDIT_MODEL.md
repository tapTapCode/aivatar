# Credit model

Monthly credits apply to the billing period and expire at its reset timestamp. Prepaid pack credits do not expire. Each debit uses eligible monthly credits first, starting with the soonest reset. Any remaining debit uses prepaid credits. A debit larger than the available balance fails in full.

The local Studio ledger records grants, their reset times, and debits. The balance view shows monthly and prepaid credits separately. Existing unclassified local balances retain their previous value as non-expiring credits.

The local grant and debit endpoints support development and manual testing. Render billing, Stripe webhook fulfillment, plan allotments, and purchase pricing require a separate billing integration. The existing checkout endpoint can create a Stripe checkout session when configured.
