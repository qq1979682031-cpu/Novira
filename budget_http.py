"""A single synchronous HTTP budget boundary; no provider retries."""

import json as jsonlib


class BudgetBlocked(RuntimeError):
    """The request did not reach transport and must not consume a retry."""

    def __init__(self, receipt):
        super().__init__(receipt.get("reason") or "budget_blocked")
        self.receipt = receipt
        self.sent = False


class BudgetRequestUnknown(RuntimeError):
    """Transport may have sent a request; automatic replay is forbidden."""

    sent = True


class BudgetAccountingError(RuntimeError):
    """Transport may have run; retain the reservation and never auto resend."""

    sent = True


class BudgetHTTP:
    """HTTP adapter bound to one server-issued request identity and purpose."""

    def __init__(
        self,
        budget,
        transport,
        request_key,
        purpose,
        enabled=True,
        pre_reserved=False,
        admission=None,
    ):
        self.budget = budget
        self.transport = transport
        self.request_key = request_key
        self.purpose = purpose
        self.enabled = enabled
        self.pre_reserved = pre_reserved
        self.admission = admission
        self.receipt = None
        self.usage = None

    def post(self, url, *, headers, json, timeout):
        """Reserve the final payload immediately before possible transmission.

        Args:
            url: Provider endpoint already resolved by the caller.
            headers: Credentials remain in memory, never in the budget ledger.
            json: Complete provider payload including messages and output limit.
            timeout: Existing finite network timeout; no retry is performed here.

        Returns:
            Original response after usage accounting, including error responses.
            The caller still owns status checks and model content parsing.

        Raises:
            BudgetBlocked: Disabled, insufficient budget or existing request.
            BudgetAccountingError: Sending may have occurred and settlement failed.
            ValueError: The complete request cannot be validated before sending.
            BudgetRequestUnknown: Transport failed; usage remains unknown.
        """
        if not self.enabled:
            raise BudgetBlocked(
                {"reason": "background_budget_disabled", "state": "disabled"}
            )
        if self.budget is None:
            raise BudgetBlocked({"reason": "budget_unavailable", "state": "blocked"})
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ValueError("invalid_provider_url")
        if (
            not isinstance(json, dict)
            or not isinstance(json.get("messages"), list)
            or not json["messages"]
        ):
            raise ValueError("complete_messages_required")
        limit = json.get("max_tokens")
        if type(limit) is not int or limit <= 0:
            raise ValueError("positive_output_limit_required")
        for message in json["messages"]:
            if not isinstance(message, dict) or not isinstance(
                message.get("role"), str
            ):
                raise TypeError("invalid_message_envelope")
        if not callable(getattr(self.transport, "post", None)):
            raise TypeError("transport_required")
        # An intentionally conservative UTF-8 byte estimate includes all payload
        # fields and framing allowance, not just conversation text. It is not
        # a provider tokenizer count or a guaranteed actual-token hard limit.
        encoded = jsonlib.dumps(json, ensure_ascii=False, allow_nan=False).encode(
            "utf-8"
        )
        estimate = len(encoded) + 512 + 32 * len(json["messages"])
        if self.admission is not None:
            grant = self.admission(estimate, limit)
            if not grant.get("allowed"):
                raise BudgetBlocked(grant)
            self.request_key = grant["request_key"]
            self.pre_reserved = True
        reserve = (
            self.budget.existing_reservation
            if self.pre_reserved
            else self.budget.reserve
        )
        self.receipt = reserve(self.request_key, self.purpose, estimate, limit)
        self.receipt["input_estimate_method"] = "full_payload_utf8_bytes_plus_framing"
        if not self.receipt.get("allowed"):
            raise BudgetBlocked(self.receipt)
        # Fail closed: never swallow a mark_sent storage failure and then send.
        # A failure here leaves a conservative hold for later investigation.
        try:
            self.budget.mark_sent(self.request_key)
        except Exception as accounting_error:
            raise BudgetAccountingError("mark_sent_state_unknown") from accounting_error
        try:
            response = self.transport.post(
                url, headers=headers, json=json, timeout=timeout
            )
        except Exception as transport_error:
            try:
                self.budget.settle(
                    self.request_key, None, "transport_exception_usage_unknown"
                )
            except Exception as accounting_error:
                raise BudgetAccountingError(
                    "transport_and_accounting_unknown"
                ) from accounting_error
            raise BudgetRequestUnknown("transport_usage_unknown") from transport_error
        try:
            body = response.json()
        except (ValueError, TypeError):
            body = None
        self.usage = body.get("usage") if isinstance(body, dict) else None
        try:
            self.budget.settle(self.request_key, self.usage, "response_received")
        except Exception as accounting_error:
            raise BudgetAccountingError(
                "response_received_accounting_failed"
            ) from accounting_error
        if not isinstance(body, dict) or (
            getattr(response, "status_code", 200) >= 400 and self.usage is None
        ):
            raise BudgetRequestUnknown("provider_response_outcome_unknown")
        return response
