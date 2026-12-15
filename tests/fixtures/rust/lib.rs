//! A tiny crate for codegraph tests.

/// A box with one value.
pub struct Box1 {
    pub value: i32,
}

impl Box1 {
    /// Makes a box.
    pub fn new(value: i32) -> Self {
        Box1 { value }
    }

    pub fn double(&self) -> i32 {
        helper(self.value)
    }
}

fn helper(x: i32) -> i32 {
    x * 2
}

pub fn run() -> i32 {
    Box1::new(3).double()
}
