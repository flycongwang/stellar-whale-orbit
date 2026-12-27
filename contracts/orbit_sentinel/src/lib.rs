#![no_std]

use soroban_sdk::{
    contract, contracterror, contractevent, contractimpl, contracttype, token, Address, BytesN,
    Env, Symbol,
};

const RETENTION_LEDGERS: u32 = 500_000;
const RENEW_BELOW: u32 = 100_000;
const MAX_CHALLENGE_LEDGERS: u32 = 120;

#[contracterror]
#[derive(Copy, Clone, Debug, Eq, PartialEq, PartialOrd, Ord)]
#[repr(u32)]
pub enum OrbitError {
    PolicyAlreadyExists = 1,
    AlertAlreadyAttested = 2,
    InvalidAmount = 3,
    NonceAlreadyUsed = 4,
    ExceedsPerTxLimit = 5,
    ExceedsWindowLimit = 6,
    ChallengeExpired = 7,
    PolicyNotFound = 8,
    InvalidPolicy = 9,
    WrongMerchant = 10,
    InvalidAlert = 11,
    ChallengeTooLong = 12,
}

#[contracttype]
enum DataKey {
    Token,
    Attestation(Address, BytesN<32>),
    Policy(Address, Address),
    Receipt(Address, Address, BytesN<32>),
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct AlertAttestation {
    pub asset_code: Symbol,
    pub amount_stroops: i128,
    pub severity: u32,
    pub source_ledger: u32,
    pub attested_ledger: u32,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct SpendingPolicy {
    pub merchant: Address,
    pub max_per_tx: i128,
    pub max_window_spend: i128,
    pub window_ledgers: u32,
    pub window_start_ledger: u32,
    pub window_spent: i128,
    pub active: bool,
}

#[contracttype]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct PaymentReceipt {
    pub owner: Address,
    pub agent: Address,
    pub merchant: Address,
    pub token: Address,
    pub amount: i128,
    pub nonce: BytesN<32>,
    pub ledger: u32,
}

#[contractevent(topics = ["alert_attested"])]
pub struct AlertAttested {
    #[topic]
    pub reporter: Address,
    #[topic]
    pub digest: BytesN<32>,
    pub attestation: AlertAttestation,
}

#[contractevent(topics = ["report_paid"])]
pub struct ReportPaid {
    #[topic]
    pub merchant: Address,
    #[topic]
    pub nonce: BytesN<32>,
    pub receipt: PaymentReceipt,
}

#[contract]
pub struct OrbitSentinelContract;

fn retain(env: &Env, key: &DataKey) {
    let extend_to = RETENTION_LEDGERS.min(env.storage().max_ttl());
    let threshold = RENEW_BELOW.min(extend_to);
    env.storage()
        .persistent()
        .extend_ttl(key, threshold, extend_to);
    env.storage().instance().extend_ttl(threshold, extend_to);
}

#[contractimpl]
impl OrbitSentinelContract {
    pub fn __constructor(env: Env, token: Address) {
        env.storage().instance().set(&DataKey::Token, &token);
    }

    pub fn attest_alert(
        env: Env,
        reporter: Address,
        digest: BytesN<32>,
        asset_code: Symbol,
        amount_stroops: i128,
        severity: u32,
        source_ledger: u32,
    ) -> Result<AlertAttestation, OrbitError> {
        reporter.require_auth();
        let ledger = env.ledger().sequence();
        if amount_stroops <= 0 || !(1..=4).contains(&severity) || source_ledger > ledger {
            return Err(OrbitError::InvalidAlert);
        }

        let key = DataKey::Attestation(reporter.clone(), digest.clone());
        let storage = env.storage().persistent();
        if storage.has(&key) {
            return Err(OrbitError::AlertAlreadyAttested);
        }
        let attestation = AlertAttestation {
            asset_code,
            amount_stroops,
            severity,
            source_ledger,
            attested_ledger: ledger,
        };
        storage.set(&key, &attestation);
        retain(&env, &key);
        AlertAttested {
            reporter,
            digest,
            attestation: attestation.clone(),
        }
        .publish(&env);
        Ok(attestation)
    }

    pub fn set_spending_policy(
        env: Env,
        owner: Address,
        agent: Address,
        merchant: Address,
        max_per_tx: i128,
        max_window_spend: i128,
        window_ledgers: u32,
    ) -> Result<(), OrbitError> {
        owner.require_auth();
        if owner == agent
            || owner == merchant
            || max_per_tx <= 0
            || max_window_spend < max_per_tx
            || window_ledgers == 0
        {
            return Err(OrbitError::InvalidPolicy);
        }

        let key = DataKey::Policy(owner, agent);
        let storage = env.storage().persistent();
        if storage.has(&key) {
            return Err(OrbitError::PolicyAlreadyExists);
        }
        storage.set(
            &key,
            &SpendingPolicy {
                merchant,
                max_per_tx,
                max_window_spend,
                window_ledgers,
                window_start_ledger: env.ledger().sequence(),
                window_spent: 0,
                active: true,
            },
        );
        retain(&env, &key);
        Ok(())
    }

    pub fn revoke_policy(env: Env, owner: Address, agent: Address) -> Result<(), OrbitError> {
        owner.require_auth();
        let key = DataKey::Policy(owner, agent);
        let storage = env.storage().persistent();
        let mut policy: SpendingPolicy = storage.get(&key).ok_or(OrbitError::PolicyNotFound)?;
        policy.active = false;
        storage.set(&key, &policy);
        retain(&env, &key);
        Ok(())
    }

    pub fn pay_x402_guarded(
        env: Env,
        owner: Address,
        agent: Address,
        merchant: Address,
        amount: i128,
        nonce: BytesN<32>,
        expires_at_ledger: u32,
    ) -> Result<PaymentReceipt, OrbitError> {
        agent.require_auth();
        if amount <= 0 {
            return Err(OrbitError::InvalidAmount);
        }
        let ledger = env.ledger().sequence();
        let remaining = expires_at_ledger
            .checked_sub(ledger)
            .ok_or(OrbitError::ChallengeExpired)?;
        if remaining > MAX_CHALLENGE_LEDGERS {
            return Err(OrbitError::ChallengeTooLong);
        }

        let storage = env.storage().persistent();
        let policy_key = DataKey::Policy(owner.clone(), agent.clone());
        let mut policy: SpendingPolicy =
            storage.get(&policy_key).ok_or(OrbitError::PolicyNotFound)?;
        if !policy.active {
            return Err(OrbitError::PolicyNotFound);
        }
        if merchant != policy.merchant {
            return Err(OrbitError::WrongMerchant);
        }
        let receipt_key = DataKey::Receipt(owner.clone(), agent.clone(), nonce.clone());
        if storage.has(&receipt_key) {
            return Err(OrbitError::NonceAlreadyUsed);
        }
        if amount > policy.max_per_tx {
            return Err(OrbitError::ExceedsPerTxLimit);
        }

        if ledger - policy.window_start_ledger >= policy.window_ledgers {
            policy.window_start_ledger = ledger;
            policy.window_spent = 0;
        }
        let next_spent = policy
            .window_spent
            .checked_add(amount)
            .ok_or(OrbitError::ExceedsWindowLimit)?;
        if next_spent > policy.max_window_spend {
            return Err(OrbitError::ExceedsWindowLimit);
        }

        let token: Address = env.storage().instance().get(&DataKey::Token).unwrap();
        let receipt = PaymentReceipt {
            owner,
            agent,
            merchant: merchant.clone(),
            token: token.clone(),
            amount,
            nonce: nonce.clone(),
            ledger,
        };
        // The treasury allows this contract to spend a limited amount of its token.
        // The contract is the spender and the separate agent signs the outer invocation.
        token::Client::new(&env, &token).transfer_from(
            &env.current_contract_address(),
            &receipt.owner,
            &merchant,
            &amount,
        );
        policy.window_spent = next_spent;
        storage.set(&policy_key, &policy);
        storage.set(&receipt_key, &receipt);
        retain(&env, &policy_key);
        retain(&env, &receipt_key);
        ReportPaid {
            merchant,
            nonce,
            receipt: receipt.clone(),
        }
        .publish(&env);
        Ok(receipt)
    }

    pub fn get_attestation(
        env: Env,
        reporter: Address,
        digest: BytesN<32>,
    ) -> Option<AlertAttestation> {
        env.storage()
            .persistent()
            .get(&DataKey::Attestation(reporter, digest))
    }

    pub fn get_policy(env: Env, owner: Address, agent: Address) -> Option<SpendingPolicy> {
        env.storage()
            .persistent()
            .get(&DataKey::Policy(owner, agent))
    }

    pub fn get_receipt(
        env: Env,
        owner: Address,
        agent: Address,
        nonce: BytesN<32>,
    ) -> Option<PaymentReceipt> {
        env.storage()
            .persistent()
            .get(&DataKey::Receipt(owner, agent, nonce))
    }
}

#[cfg(test)]
mod test;
