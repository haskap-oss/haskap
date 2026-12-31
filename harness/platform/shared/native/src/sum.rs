// harness/platform/shared/native/src/sum.rs
// Purpose: Adds numbers up to the same last digit as Python's sum() does, which carries what each addition loses.
// Used by: host/estimate.rs, host/replan.rs, host/requests.rs.

// What was added up so far.
#[derive(Clone, Copy, Debug, Default)]
pub struct Sum {
    so_far: f64,
    lost: f64,
}

impl Sum {
    pub fn add(&mut self, more: f64) {
        let was = self.so_far;
        self.so_far += more;
        self.lost += if was.abs() >= more.abs() {
            (was - self.so_far) + more
        } else {
            (more - self.so_far) + was
        };
    }

    // Adds what ``more`` added up.
    pub fn join(&mut self, more: Sum) {
        self.add(more.so_far);
        self.lost += more.lost;
    }

    pub fn total(self) -> f64 {
        if self.lost.is_finite() {
            self.so_far + self.lost
        } else {
            self.so_far
        }
    }
}

impl FromIterator<f64> for Sum {
    fn from_iter<I: IntoIterator<Item = f64>>(all: I) -> Self {
        let mut sum = Sum::default();
        all.into_iter().for_each(|one| sum.add(one));
        sum
    }
}
