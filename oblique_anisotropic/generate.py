#!/usr/bin/env python3
"""Generate test data exposing errors in image gradients with respect to scanner space.

Images are sampled analytically from functions defined in scanner space, so that the
correct answer of any gradient or registration computation is known exactly and does
not depend on interpolation.

Geometry:
  - "oblique": voxel size 1.0 x 2.0 x 3.5 mm, image axes rotated strongly away from
    every scanner axis (no image axis within 30 degrees of any scanner axis).
  - "axial": the same voxel sizes and matrix size, image axes aligned with scanner axes.
  - "target": 2.0 mm isotropic voxels, aligned with scanner axes.

Files written (into the output directory given as the only argument):
  ramp_oblique.nii.gz     f(x) = 100 + a.x on the oblique grid, with unit vector a
  ramp_axial.nii.gz       the same function on the axial grid
  ramp_oblique_gradient.nii.gz  4D: the constant scanner-space gradient a on the oblique grid
  ramp_axial_gradient.nii.gz    4D: the same on the axial grid
  ramp_shift.txt          translation by +s.a (s = RAMP_SHIFT mm): see below
  mask_oblique.nii.gz     interior of the oblique grid (MASK_MARGIN voxels removed at every face)
  mask_axial.nii.gz       the same voxels of the axial grid
                          (registration resamples images onto a zero-filled grid, so that the
                          image boundaries would otherwise generate gradients unrelated to a)
  blobs_oblique.nii.gz    g(x), a sum of anisotropic Gaussians, on the oblique grid
  blobs_target.nii.gz     g(T^-1 x) on the target grid
  blobs_transform.txt     the rigid transform T

Conventions (as for test data moving.mif.gz / template.mif.gz / moving2template.txt):
  mrtransform -linear uses the "reverse" convention: the matrix M maps positions in the output
  to positions in the input, so that "mrtransform image2 -linear M" (header-only) yields
  image1(y) = image2(M y). Registering such an image1 to image2 must give a transform A
  for which "transformcompose M A <result>" yields the identity.
  - blobs_oblique  = mrtransform(blobs_target, -linear blobs_transform.txt)
  - ramp_oblique   = mrtransform(ramp_oblique - s, -linear ramp_shift.txt),
    since f(x) - s = f(x - s.a) for a linear ramp, and f(y + s.a) - s = f(y).
  The ramp registration problem is deliberately degenerate: any translation t with
  a.t = s (and any rotation about a) is optimal. A gradient descent starting from the
  identity moves only along the cost gradient, which is parallel to a if and only if the
  image gradient with respect to scanner space is correct; the result is then exactly
  ramp_shift.txt, whereas an erroneous gradient direction yields a different translation
  that satisfies the same constraint.
"""

import math
import os
import sys

import numpy
import nibabel


RAMP_DIRECTION = numpy.array([1.0, 2.0, 2.0]) / 3.0  # unit vector, intensity per mm
RAMP_OFFSET = 100.0
RAMP_SHIFT = 4.0  # mm along RAMP_DIRECTION

VOXEL_SIZE = numpy.array([1.0, 2.0, 3.5])
MATRIX_SIZE = numpy.array([48, 30, 18])
MASK_MARGIN = numpy.array([6, 3, 2])

TARGET_VOXEL_SIZE = 2.0
TARGET_MATRIX_SIZE = numpy.array([36, 36, 36])


def rotation(axis, angle_degrees):
  axis = numpy.asarray(axis, dtype=float)
  axis = axis / numpy.linalg.norm(axis)
  angle = math.radians(angle_degrees)
  cross = numpy.array([[0.0, -axis[2], axis[1]],
                       [axis[2], 0.0, -axis[0]],
                       [-axis[1], axis[0], 0.0]])
  return numpy.eye(3) + math.sin(angle) * cross + (1.0 - math.cos(angle)) * cross.dot(cross)


# Strongly oblique orientation: product of rotations about the three scanner axes
OBLIQUE_ROTATION = rotation([0, 0, 1], 35.0).dot(rotation([0, 1, 0], -40.0)).dot(rotation([1, 0, 0], 50.0))

# Known rigid transform between blobs_target and blobs_oblique
BLOBS_TRANSFORM = numpy.eye(4)
BLOBS_TRANSFORM[:3, :3] = rotation([0.3, -0.5, 0.8], 12.0)
BLOBS_TRANSFORM[:3, 3] = [3.0, -2.0, 4.5]

# Anisotropic Gaussians: (centre in mm, standard deviations in mm along a rotated frame, rotation, amplitude)
BLOBS = [
  ([0.0, 0.0, 0.0], [18.0, 14.0, 11.0], rotation([1, 1, 0], 20.0), 60.0),
  ([12.0, 6.0, -5.0], [7.0, 5.0, 9.0], rotation([0, 1, 1], 45.0), 80.0),
  ([-10.0, 9.0, 7.0], [6.0, 8.0, 5.0], rotation([1, 0, 1], -30.0), -50.0),
  ([4.0, -13.0, 9.0], [5.0, 6.0, 6.0], rotation([1, 2, 3], 60.0), 70.0),
  ([-7.0, -6.0, -11.0], [8.0, 5.0, 6.0], rotation([3, 1, 2], 15.0), 45.0),
]


def voxel2scanner(rotation_matrix, voxel_size, matrix_size):
  """Affine with the centre of the voxel grid at the scanner-space origin."""
  affine = numpy.eye(4)
  affine[:3, :3] = rotation_matrix.dot(numpy.diag(voxel_size))
  centre_voxel = (numpy.asarray(matrix_size, dtype=float) - 1.0) / 2.0
  affine[:3, 3] = -affine[:3, :3].dot(centre_voxel)
  return affine


def scanner_positions(affine, matrix_size):
  grid = numpy.meshgrid(*[numpy.arange(n, dtype=float) for n in matrix_size], indexing='ij')
  voxels = numpy.stack([g.ravel() for g in grid] + [numpy.ones(grid[0].size)])
  return affine.dot(voxels)[:3].T.reshape(tuple(matrix_size) + (3,))


def ramp(positions):
  return RAMP_OFFSET + positions.dot(RAMP_DIRECTION)


def blobs(positions):
  result = numpy.zeros(positions.shape[:-1])
  for centre, stdevs, frame, amplitude in BLOBS:
    local = (positions - numpy.asarray(centre)).dot(frame) / numpy.asarray(stdevs)
    result += amplitude * numpy.exp(-0.5 * numpy.sum(local * local, axis=-1))
  return result


def save(data, affine, path, dtype=numpy.float32):
  image = nibabel.Nifti1Image(numpy.asarray(data, dtype=dtype), affine)
  image.header.set_xyzt_units('mm')
  image.set_sform(affine, code=1)
  image.set_qform(affine, code=1)
  nibabel.save(image, path)


def save_matrix(matrix, path):
  with open(path, 'w') as f:
    for row in matrix:
      f.write(' '.join('%.10g' % value for value in row) + '\n')


def report_geometry():
  angles = numpy.degrees(numpy.arccos(numpy.clip(numpy.abs(OBLIQUE_ROTATION), 0.0, 1.0)))
  print('Minimum angle between any image axis and its nearest scanner axis: %.1f deg'
        % numpy.min(numpy.min(angles, axis=0)))
  V = numpy.diag(VOXEL_SIZE)
  R = OBLIQUE_ROTATION
  a = RAMP_DIRECTION
  # Interpolators (linear registration): correct row gradient a^T; erroneous a^T R V R^T V^-1
  linear_error = a.dot(R).dot(V).dot(R.T).dot(numpy.linalg.inv(V))
  # Gradient3D (non-linear registration): correct a; erroneous R V R^T a (per-index derivatives)
  nonlinear_error = R.dot(V).dot(R.T).dot(a)
  for label, vector in (('interpolator gradient', linear_error), ('Gradient3D', nonlinear_error)):
    cosine = vector.dot(a) / numpy.linalg.norm(vector)
    print('Direction error of erroneous %s (oblique grid): %.1f deg; magnitude ratio %.2f'
          % (label, math.degrees(math.acos(min(1.0, cosine))), numpy.linalg.norm(vector)))
  nonlinear_axial = V.dot(a)
  cosine = nonlinear_axial.dot(a) / numpy.linalg.norm(nonlinear_axial)
  print('Direction error of erroneous Gradient3D (axial grid): %.1f deg' % math.degrees(math.acos(cosine)))


def main():
  if len(sys.argv) != 2:
    sys.stderr.write('Usage: ' + sys.argv[0] + ' <output directory>\n')
    sys.exit(1)
  out_dir = sys.argv[1]
  if not os.path.isdir(out_dir):
    os.makedirs(out_dir)
  report_geometry()

  oblique = voxel2scanner(OBLIQUE_ROTATION, VOXEL_SIZE, MATRIX_SIZE)
  axial = voxel2scanner(numpy.eye(3), VOXEL_SIZE, MATRIX_SIZE)
  target = voxel2scanner(numpy.eye(3), [TARGET_VOXEL_SIZE] * 3, TARGET_MATRIX_SIZE)

  oblique_positions = scanner_positions(oblique, MATRIX_SIZE)
  save(ramp(oblique_positions), oblique, os.path.join(out_dir, 'ramp_oblique.nii.gz'))
  save(ramp(scanner_positions(axial, MATRIX_SIZE)), axial, os.path.join(out_dir, 'ramp_axial.nii.gz'))
  gradient = numpy.broadcast_to(RAMP_DIRECTION, tuple(MATRIX_SIZE) + (3,))
  save(gradient, oblique, os.path.join(out_dir, 'ramp_oblique_gradient.nii.gz'))
  save(gradient, axial, os.path.join(out_dir, 'ramp_axial_gradient.nii.gz'))
  shift = numpy.eye(4)
  shift[:3, 3] = RAMP_SHIFT * RAMP_DIRECTION
  save_matrix(shift, os.path.join(out_dir, 'ramp_shift.txt'))
  mask = numpy.zeros(tuple(MATRIX_SIZE), dtype=numpy.uint8)
  mask[tuple(slice(m, n - m) for m, n in zip(MASK_MARGIN, MATRIX_SIZE))] = 1
  save(mask, oblique, os.path.join(out_dir, 'mask_oblique.nii.gz'), numpy.uint8)
  save(mask, axial, os.path.join(out_dir, 'mask_axial.nii.gz'), numpy.uint8)

  save(blobs(oblique_positions), oblique, os.path.join(out_dir, 'blobs_oblique.nii.gz'))
  target_positions = scanner_positions(target, TARGET_MATRIX_SIZE)
  inverse = numpy.linalg.inv(BLOBS_TRANSFORM)
  transformed = target_positions.dot(inverse[:3, :3].T) + inverse[:3, 3]
  save(blobs(transformed), target, os.path.join(out_dir, 'blobs_target.nii.gz'))
  save_matrix(BLOBS_TRANSFORM, os.path.join(out_dir, 'blobs_transform.txt'))


if __name__ == '__main__':
  main()
