use super::*;
use soroban_sdk::{
    testutils::{Address as _, Ledger},
    token::{Client as TokenClient, StellarAssetClient},
};

struct Fixture {
    env: Env,
    contract: Address,
    token: Address,
    owner: Address,
    agent: Address,
    merchant: Address,
}

impl Fixture {
    fn new() -> Self {
        let env = Env::default();
        env.mock_all_auths();
        let token = env
            .register_stellar_asset_contract_v2(Address::generate(&env))
            .address();
        let contract = env.register(OrbitSentinelContract, (token.clone(),));
        let owner = Address::generate(&env);
        let agent = Address::generate(&env);
        let merchant = Address::generate(&env);
        StellarAssetClient::new(&env, &token).mint(&owner, &1000);
        OrbitSentinelContractClient::new(&env, &contract)
            .set_spending_policy(&owner, &agent, &merchant, &10, &15, &50);
        TokenClient::new(&env, &token).approve(&owner, &contract, &100, &200);
        Self {
            env,
            contract,
            token,
            owner,
            agent,
            merchant,
        }
    }

    fn client(&self) -> OrbitSentinelContractClient<'_> {
        OrbitSentinelContractClient::new(&self.env, &self.contract)
    }

    fn nonce(&self, byte: u8) -> BytesN<32> {
        BytesN::from_array(&self.env, &[byte; 32])
    }

    fn pay(&self, amount: i128, nonce: u8, expiry: u32) -> Result<PaymentReceipt, OrbitError> {
        match self.client().try_pay_x402_guarded(
            &self.owner,
            &self.agent,
            &self.merchant,
            &amount,
            &self.nonce(nonce),
            &expiry,
        ) {
            Ok(Ok(receipt)) => Ok(receipt),
            Err(Ok(error)) => Err(error),
            other => panic!("Unexpected invocation result: {other:?}"),
        }
    }
}

#[test]
fn attestation_is_reporter_scoped() {
    let f = Fixture::new();
    let client = f.client();
    let digest = f.nonce(1);
    let asset = Symbol::new(&f.env, "BENJI");
    let rec = client.attest_alert(&f.agent, &digest, &asset, &500, &4, &0);
    assert_eq!(client.get_attestation(&f.agent, &digest), Some(rec));
    assert_eq!(
        client.try_attest_alert(&f.agent, &digest, &asset, &500, &4, &0),
        Err(Ok(OrbitError::AlertAlreadyAttested))
    );
    assert!(client.get_attestation(&f.owner, &digest).is_none());
    client.attest_alert(&f.owner, &digest, &asset, &500, &4, &0);
}

#[test]
fn agent_uses_owner_allowance_and_gets_one_receipt() {
    let f = Fixture::new();
    let receipt = f.pay(10, 1, 20).unwrap();
    assert_eq!(receipt.owner, f.owner);
    let client = f.client();
    assert_eq!(
        client.get_receipt(&f.owner, &f.agent, &f.nonce(1)),
        Some(receipt)
    );
    assert_eq!(f.pay(10, 1, 20), Err(OrbitError::NonceAlreadyUsed));
    let token = TokenClient::new(&f.env, &f.token);
    assert_eq!(token.balance(&f.owner), 990);
    assert_eq!(token.balance(&f.agent), 0);
    assert_eq!(token.balance(&f.merchant), 10);
    assert_eq!(token.allowance(&f.owner, &f.contract), 90);
}

#[test]
fn caps_expiry_and_merchant_are_enforced() {
    let f = Fixture::new();
    assert_eq!(f.pay(11, 1, 20), Err(OrbitError::ExceedsPerTxLimit));
    assert_eq!(f.pay(10, 2, 20).unwrap().amount, 10);
    assert_eq!(f.pay(6, 3, 20), Err(OrbitError::ExceedsWindowLimit));
    assert_eq!(
        f.client()
            .try_pay_x402_guarded(&f.owner, &f.agent, &f.agent, &1, &f.nonce(4), &20),
        Err(Ok(OrbitError::WrongMerchant))
    );
    f.env
        .ledger()
        .with_mut(|ledger| ledger.sequence_number = 50);
    assert_eq!(f.pay(1, 5, 49), Err(OrbitError::ChallengeExpired));
    assert_eq!(f.pay(1, 5, 171), Err(OrbitError::ChallengeTooLong));
    assert_eq!(f.pay(10, 5, 50).unwrap().amount, 10);
}

#[test]
fn owner_can_revoke_without_resetting_a_policy() {
    let f = Fixture::new();
    let client = f.client();
    assert_eq!(
        client.try_set_spending_policy(&f.owner, &f.agent, &f.merchant, &50, &50, &50),
        Err(Ok(OrbitError::PolicyAlreadyExists))
    );
    client.revoke_policy(&f.owner, &f.agent);
    assert_eq!(f.pay(1, 1, 20), Err(OrbitError::PolicyNotFound));
}

#[test]
fn unchecked_agent_cannot_charge_and_revoked_allowance_is_atomic() {
    let f = Fixture::new();
    let client = f.client();
    f.env.mock_auths(&[]);
    assert!(client
        .try_pay_x402_guarded(&f.owner, &f.agent, &f.merchant, &1, &f.nonce(1), &20)
        .is_err());
    assert!(client.try_revoke_policy(&f.owner, &f.agent).is_err());

    f.env.mock_all_auths();
    TokenClient::new(&f.env, &f.token).approve(&f.owner, &f.contract, &0, &200);
    assert!(client
        .try_pay_x402_guarded(&f.owner, &f.agent, &f.merchant, &1, &f.nonce(1), &20)
        .is_err());
    assert!(client
        .get_receipt(&f.owner, &f.agent, &f.nonce(1))
        .is_none());
    assert_eq!(
        client.get_policy(&f.owner, &f.agent).unwrap().window_spent,
        0
    );
}
