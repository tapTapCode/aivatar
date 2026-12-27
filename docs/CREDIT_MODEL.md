# Credit model

Monthly credits apply to the billing period and expire at its reset timestamp. Prepaid pack credits do not expire. Each debit uses eligible monthly credits first, starting with the soonest reset. Any remaining debit uses prepaid credits. A debit larger than the available balance fails in full.

The local Studio ledger records grants, their reset times, and debits. The balance view shows monthly and prepaid credits separately. Existing unclassified local balances retain their previous value as non-expiring credits.

Configure the credit allotments and render rate using the [billing setup guide](COMMERCIAL_DEPLOYMENT.md). A paid Stripe pack adds a non-expiring grant. A paid subscription invoice adds a monthly grant with its reset time taken from the invoiced subscription period.

Studio estimates credits during review and debits once per successfully delivered production. The amount is the actual exported seconds multiplied by the configured credits-per-minute rate and divided by 60, rounded up to the nearest 0.001 credit. Demo renders are free. If the final balance is insufficient, the video stays unavailable until the balance is replenished and the job is retried. Studio does not reserve credits during rendering.
