pub mod actions;
pub mod assignments;
pub mod capture;
pub mod metrics;
pub mod store;
#[cfg(test)]
mod tests;
pub mod tools;
use std::{env, path::PathBuf};
#[cfg(test)]
use store::Store;

pub type Result<T, E = String> = std::result::Result<T, E>;

fn home() -> Result<PathBuf> {
    env::var_os("HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .ok_or("invalid home".into())
}
