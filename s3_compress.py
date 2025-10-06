#!/usr/bin/env python3
"""
S3 Directory Compression Tool

Compresses files in an S3 directory into a single archive to reduce data transfer costs.
Input: s3://bucket/path/directory/
Output: s3://bucket/path/directory.tar.gz

Usage:
    python s3_compress.py --s3-uri s3://bucket/path/directory/
"""

import argparse
import os
import tempfile
import tarfile
import zipfile
import gzip
import shutil
from pathlib import Path
from urllib.parse import urlparse
import boto3
from botocore.exceptions import ClientError

class S3Compressor:
    """Compress files in S3 directories to reduce data transfer costs."""

    def __init__(self, compression_format='tar.gz'):
        """
        Initialize S3 compressor.

        Args:
            compression_format: Format for compression ('tar.gz', 'zip', 'tar.zst')
        """
        self.compression_format = compression_format
        self.s3_client = boto3.client('s3')

    def parse_s3_uri(self, s3_uri):
        """Parse S3 URI into bucket and key components."""
        parsed = urlparse(s3_uri)
        if parsed.scheme != 's3':
            raise ValueError(f"Invalid S3 URI: {s3_uri}")

        bucket = parsed.netloc
        # Remove leading slash and ensure trailing slash for directory
        key_prefix = parsed.path.lstrip('/')
        if not key_prefix.endswith('/'):
            key_prefix += '/'

        return bucket, key_prefix

    def list_s3_files(self, bucket, key_prefix):
        """List all files in the S3 directory."""
        print(f"📋 Listing files in s3://{bucket}/{key_prefix}")

        files = []
        paginator = self.s3_client.get_paginator('list_objects_v2')

        try:
            for page in paginator.paginate(Bucket=bucket, Prefix=key_prefix):
                if 'Contents' in page:
                    for obj in page['Contents']:
                        # Skip the directory itself and subdirectories
                        if not obj['Key'].endswith('/'):
                            files.append({
                                'key': obj['Key'],
                                'size': obj['Size'],
                                'relative_path': obj['Key'][len(key_prefix):]
                            })
        except ClientError as e:
            raise Exception(f"Error listing S3 objects: {e}")

        total_size_gb = sum(f['size'] for f in files) / (1024**3)
        print(f"📊 Found {len(files)} files, total size: {total_size_gb:.2f} GB")

        return files

    def download_files(self, bucket, files, temp_dir):
        """Download files from S3 to temporary directory."""
        print(f"⬇️ Downloading {len(files)} files to temporary directory...")

        downloaded_paths = []
        total_downloaded = 0

        for i, file_info in enumerate(files, 1):
            # Create local file path maintaining directory structure
            local_path = Path(temp_dir) / file_info['relative_path']
            local_path.parent.mkdir(parents=True, exist_ok=True)

            try:
                # Download file
                self.s3_client.download_file(bucket, file_info['key'], str(local_path))
                downloaded_paths.append(local_path)
                total_downloaded += file_info['size']

                # Progress indicator
                if i % 10 == 0 or i == len(files):
                    progress = (i / len(files)) * 100
                    size_gb = total_downloaded / (1024**3)
                    print(f"   📁 Progress: {i}/{len(files)} files ({progress:.1f}%) - {size_gb:.2f} GB downloaded")

            except ClientError as e:
                print(f"⚠️ Failed to download {file_info['key']}: {e}")
                continue

        print(f"✅ Downloaded {len(downloaded_paths)} files successfully")
        return downloaded_paths

    def create_archive(self, source_dir, output_path, compression_format):
        """Create compressed archive from directory."""
        print(f"🗜️ Creating {compression_format} archive...")

        if compression_format == 'tar.gz':
            with tarfile.open(output_path, 'w:gz', compresslevel=6) as tar:
                # Add all files with relative paths
                for file_path in Path(source_dir).rglob('*'):
                    if file_path.is_file():
                        # Calculate relative path from source directory
                        arcname = file_path.relative_to(source_dir)
                        tar.add(file_path, arcname=arcname)

        elif compression_format == 'zip':
            with zipfile.ZipFile(output_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as zip_file:
                for file_path in Path(source_dir).rglob('*'):
                    if file_path.is_file():
                        arcname = file_path.relative_to(source_dir)
                        zip_file.write(file_path, arcname=arcname)

        elif compression_format == 'tar.zst':
            # Note: Requires zstd package (pip install zstandard)
            try:
                import zstandard as zstd
                with open(output_path, 'wb') as f:
                    cctx = zstd.ZstdCompressor(level=6)
                    with cctx.stream_writer(f) as compressor:
                        with tarfile.open(fileobj=compressor, mode='w|') as tar:
                            for file_path in Path(source_dir).rglob('*'):
                                if file_path.is_file():
                                    arcname = file_path.relative_to(source_dir)
                                    tar.add(file_path, arcname=arcname)
            except ImportError:
                raise ImportError("zstandard package required for .tar.zst format: pip install zstandard")
        else:
            raise ValueError(f"Unsupported compression format: {compression_format}")

        # Get compression ratio
        original_size = sum(f.stat().st_size for f in Path(source_dir).rglob('*') if f.is_file())
        compressed_size = Path(output_path).stat().st_size
        compression_ratio = (1 - compressed_size / original_size) * 100

        print(f"✅ Archive created: {Path(output_path).name}")
        print(f"📊 Original: {original_size / (1024**3):.2f} GB → Compressed: {compressed_size / (1024**3):.2f} GB")
        print(f"🎯 Compression ratio: {compression_ratio:.1f}%")

        return compressed_size

    def upload_archive(self, archive_path, bucket, key_prefix):
        """Upload compressed archive to S3."""
        # Determine output key (remove trailing slash and add extension)
        output_key = key_prefix.rstrip('/') + f'.{self.compression_format}'

        print(f"⬆️ Uploading archive to s3://{bucket}/{output_key}")

        try:
            # Upload with progress callback
            file_size = Path(archive_path).stat().st_size

            def upload_callback(bytes_transferred):
                progress = (bytes_transferred / file_size) * 100
                print(f"\r   📤 Upload progress: {progress:.1f}% ({bytes_transferred / (1024**2):.1f} MB)", end='', flush=True)

            self.s3_client.upload_file(
                str(archive_path),
                bucket,
                output_key,
                Callback=upload_callback
            )
            print(f"\n✅ Archive uploaded successfully to s3://{bucket}/{output_key}")
            return f"s3://{bucket}/{output_key}"

        except ClientError as e:
            raise Exception(f"Failed to upload archive: {e}")

    def compress_s3_directory(self, s3_uri, delete_originals=False, dry_run=False):
        """
        Main method to compress an S3 directory.

        Args:
            s3_uri: S3 URI of directory to compress (e.g., s3://bucket/path/dir/)
            delete_originals: Whether to delete original files after compression
            dry_run: Only show what would be done without actually doing it
        """
        print(f"🚀 Starting S3 directory compression")
        print(f"📂 Source: {s3_uri}")
        print(f"🗜️ Format: {self.compression_format}")
        print(f"🔄 Dry run: {dry_run}")

        # Parse S3 URI
        bucket, key_prefix = self.parse_s3_uri(s3_uri)

        # List files in directory
        files = self.list_s3_files(bucket, key_prefix)

        if not files:
            print("❌ No files found in the specified directory")
            return None

        if dry_run:
            total_size_gb = sum(f['size'] for f in files) / (1024**3)
            print(f"🔍 DRY RUN: Would compress {len(files)} files ({total_size_gb:.2f} GB)")
            output_key = key_prefix.rstrip('/') + f'.{self.compression_format}'
            print(f"📤 Would create: s3://{bucket}/{output_key}")
            return f"s3://{bucket}/{output_key}"

        # Create temporary directory
        with tempfile.TemporaryDirectory() as temp_dir:
            print(f"📁 Using temporary directory: {temp_dir}")

            # Download files
            downloaded_files = self.download_files(bucket, files, temp_dir)

            if not downloaded_files:
                print("❌ No files downloaded successfully")
                return None

            # Create archive
            archive_name = f"compressed.{self.compression_format}"
            archive_path = Path(temp_dir) / archive_name

            compressed_size = self.create_archive(temp_dir, archive_path, self.compression_format)

            # Upload archive
            output_s3_uri = self.upload_archive(archive_path, bucket, key_prefix)

            # Optionally delete original files
            if delete_originals:
                print(f"🗑️ Deleting {len(files)} original files...")
                for file_info in files:
                    try:
                        self.s3_client.delete_object(Bucket=bucket, Key=file_info['key'])
                    except ClientError as e:
                        print(f"⚠️ Failed to delete {file_info['key']}: {e}")
                print("✅ Original files deleted")

            return output_s3_uri

def main():
    """Command line interface for S3 directory compression."""
    parser = argparse.ArgumentParser(
        description="Compress files in S3 directory to reduce data transfer costs",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Compress directory to tar.gz
  python s3_compress.py --s3-uri s3://bucket/mosaics/rgb/

  # Compress to zip format
  python s3_compress.py --s3-uri s3://bucket/mosaics/rgb/ --format zip

  # Dry run to see what would be compressed
  python s3_compress.py --s3-uri s3://bucket/mosaics/rgb/ --dry-run

  # Compress and delete original files
  python s3_compress.py --s3-uri s3://bucket/mosaics/rgb/ --delete-originals
        """
    )

    parser.add_argument(
        '--s3-uri',
        required=True,
        help='S3 URI of directory to compress (e.g., s3://bucket/path/directory/)'
    )

    parser.add_argument(
        '--format',
        choices=['tar.gz', 'zip', 'tar.zst'],
        default='tar.gz',
        help='Compression format (default: tar.gz)'
    )

    parser.add_argument(
        '--delete-originals',
        action='store_true',
        help='Delete original files after successful compression'
    )

    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Show what would be done without actually doing it'
    )

    args = parser.parse_args()

    try:
        # Create compressor
        compressor = S3Compressor(compression_format=args.format)

        # Compress directory
        result = compressor.compress_s3_directory(
            s3_uri=args.s3_uri,
            delete_originals=args.delete_originals,
            dry_run=args.dry_run
        )

        if result:
            print(f"\n🎉 Compression completed successfully!")
            print(f"📤 Output: {result}")
        else:
            print(f"\n❌ Compression failed")
            exit(1)

    except Exception as e:
        print(f"\n❌ Error: {e}")
        exit(1)

if __name__ == "__main__":
    main()